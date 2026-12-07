"""Profile commands and native-session isolation without live AstrBot or QQ."""
import asyncio
import copy
import json
import time
import types
import unittest
from dataclasses import replace
from unittest.mock import patch

import test_adapter
from test_adapter import Event, PLUGIN, request
from test_memory import message, scope
from test_v140 import response, chain
from result_helpers import parse_result


class CommandEvent(Event):
    def __init__(self, text="cm list", admin=True, **kwargs):
        super().__init__(text, **kwargs)
        self.admin = admin
        self.is_at_or_wake_command = True
        self.stopped = False

    def is_admin(self):
        return self.admin

    def stop_event(self):
        self.stopped = True

    def plain_result(self, text):
        result = types.SimpleNamespace(text=text, stopped=False)
        def stop():
            result.stopped = True
            return result
        result.stop_event = stop
        return result


class Conversations:
    def __init__(self):
        self.current = {}
        self.rows = {}
        self.counter = 0
        self.deleted = []

    async def get_curr_conversation_id(self, umo):
        return self.current.get(umo)

    async def get_conversation(self, umo, cid):
        return copy.deepcopy(self.rows.get(cid))

    async def new_conversation(self, umo, platform_id=None, content=None, title=None, persona_id=None):
        self.counter += 1
        cid = "native-" + str(self.counter)
        self.rows[cid] = types.SimpleNamespace(cid=cid, user_id=umo, history=json.dumps(content or []),
                                               persona_id=persona_id, token_usage=0)
        self.current[umo] = cid
        return cid

    async def switch_conversation(self, umo, cid):
        self.current[umo] = cid

    async def delete_conversation(self, umo, cid):
        self.rows.pop(cid, None)
        self.deleted.append((umo, cid))
        if self.current.get(umo) == cid:
            del self.current[umo]

    def save(self, req, text):
        self.rows[req.conversation.cid].history = json.dumps(
            req.contexts + [{"role": "user", "content": req.prompt}, {"role": "assistant", "content": text}]
        )


class ProfileTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await test_adapter.AdapterTests.asyncSetUp(self)
        self.manager = Conversations()
        self.context.conversation_manager = self.manager
        self.serial = 0
        self.config["personal_context"] = {"enabled": True, "updates_enabled": True, "automatic_enabled": True}
        self.config["group_context"] = {"enabled": True, "updates_enabled": True, "automatic_enabled": True}
        self.config["bot_context"] = {"enabled": True, "updates_enabled": True, "automatic_enabled": True}
        self.config["context"] = {"recent_group_enabled": True}

    asyncTearDown = test_adapter.AdapterTests.asyncTearDown

    async def active(self, platform="adapter-a", bot="999999"):
        return await self.plugin.engine.profile("active", platform, bot)

    async def command(self, text, **kwargs):
        self.serial += 1
        event = CommandEvent(text, source="command-"+str(self.serial), **kwargs)
        # The ordinary recorder may run before the command handler.
        await self.plugin.record_group_message(event)
        results = [r async for r in self.plugin.manage_profiles(event)]
        self.assertTrue(event.stopped)
        self.assertTrue(results[0].stopped)
        return results[0].text

    async def turn(self, text="chat", group="100", finish=False):
        self.serial += 1
        event = CommandEvent(text, source="message-"+str(self.serial), group=group)
        event.is_at_or_wake_command = False
        umo = event.unified_msg_origin
        cid = await self.manager.get_curr_conversation_id(umo)
        if not cid:
            cid = await self.manager.new_conversation(umo)
        req = request()
        req.prompt = text
        req.conversation = await self.manager.get_conversation(umo, cid)
        req.contexts = json.loads(req.conversation.history)
        await self.plugin.assemble_context(event, req)
        if finish:
            await self.plugin.record_llm_response(event, response("reply to "+text))
            self.manager.save(req, "reply to "+text)
        return event, req

    def state(self, event):
        return event.get_extra(PLUGIN.PREFIX + "recall")

    async def cards(self, event, prefix):
        await self.plugin.update_personal_context(event, "111111", 0, confirmed=prefix+"PERSON")
        await self.plugin.update_bot_context(event, 0, content=prefix+"BOT")
        await self.plugin.update_group_context(event, 0, content=prefix+"GROUP")

    async def test_admin_commands_not_archived_and_do_not_reach_model(self):
        before = await self.active()
        text = await self.command("cm new", admin=False)
        self.assertIn("只有 AstrBot 管理员", text)
        self.assertEqual((await self.active())["key"], before["key"])
        for kwargs in ({"group": "200"},):
            self.config["basic"] = {"group_ids": ["100"]}
            self.assertIn("已启用", await self.command("cm new", **kwargs))
        self.config.pop("basic")
        for command in ("cm", "cm help", "cm list", "cm unknown", "cm new extra"):
            self.assertTrue(await self.command(command))
        rows = await self.plugin.engine.db("search", scope(), "", 100)
        self.assertEqual(rows, [])
        event = CommandEvent("cm new")
        req = request([{"role": "user", "content": "ordinary"}])
        await self.plugin.assemble_context(event, req)
        self.assertIsNone(self.state(event))
        self.assertEqual([t.name for t in req.func_tool.tools], ["unrelated_tool"])

    async def test_create_rename_switch_names_and_stable_ids(self):
        await self.turn("legacy", finish=True)
        self.assertIn("当前档案", await self.command("cm new"))
        created = await self.active()
        self.assertEqual(len(created["short_id"]), 4)
        self.assertNotEqual(created["short_id"], "default")
        self.assertIn("已重命名", await self.command(f"cm rename {created['short_id']} a_meaningful_profile_name"))
        self.assertEqual((await self.active())["key"], created["key"])
        listing = await self.command("cm list")
        self.assertIn("* "+created["short_id"], listing)
        self.assertIn("default", listing)
        await self.command("cm switch default")
        await self.command("cm switch a_meaningful_profile_name")
        self.assertEqual((await self.active())["key"], created["key"])
        for name in ("bad name", "../bad", "a/b", "a"*65, "default"):
            before = await self.active()
            await self.command(f"cm rename {created['short_id']} {name}")
            self.assertEqual((await self.active())["name"], before["name"])
        await self.command("cm rename default 原来的人设")
        await self.command("cm switch 原来的人设")
        self.assertEqual((await self.active())["short_id"], "default")

    async def test_all_cards_and_archive_are_isolated_and_restored(self):
        old_event, _ = await self.turn("OLD_EVIDENCE", finish=True)
        await self.cards(old_event, "OLD_")
        await self.command("cm new")
        new_event, req = await self.turn("NEW_EVIDENCE", finish=True)
        text = "".join(p.text for p in req.extra_user_content_parts)
        for marker in ("OLD_PERSON", "OLD_BOT", "OLD_GROUP", "OLD_EVIDENCE"):
            self.assertNotIn(marker, text)
        self.assertEqual(parse_result(await self.plugin.search_memory(new_event, "OLD_EVIDENCE"))["messages"], [])
        for call in (self.plugin.get_personal_context(new_event, "111111"),
                     self.plugin.get_bot_context(new_event), self.plugin.get_group_context(new_event)):
            self.assertNotIn("OLD_", await call)
        await self.cards(new_event, "NEW_")
        await self.command("cm switch default")
        restored, req = await self.turn("restored")
        text = "".join(p.text for p in req.extra_user_content_parts)
        self.assertIn("OLD_BOT", text)
        self.assertIn("OLD_GROUP", text)
        self.assertIn("OLD_PERSON", await self.plugin.get_personal_context(restored, "111111"))
        self.assertEqual(parse_result(await self.plugin.search_memory(restored, "NEW_EVIDENCE"))["messages"], [])

    async def test_selection_is_cross_group_but_history_permissions_remain(self):
        await self.command("cm new")
        active = await self.active()
        a, _ = await self.turn("GROUP_A", finish=True)
        await self.cards(a, "SHARED_")
        b, req = await self.turn("GROUP_B", group="200")
        self.assertEqual(self.state(b).scope.profile, active["key"])
        self.assertIn("SHARED_PERSON", await self.plugin.get_personal_context(b, "111111"))
        self.assertIn("SHARED_BOT", await self.plugin.get_bot_context(b))
        self.assertNotIn("SHARED_GROUP", await self.plugin.get_group_context(b))
        self.assertIn("未开启跨群", await self.plugin.search_memory(b, "GROUP_A", search_scope="shared"))
        self.config["cross_group"] = {"enabled": True}
        b, _ = await self.turn("search", group="200")
        self.assertIn("GROUP_A", await self.plugin.search_memory(b, "GROUP_A", search_scope="shared"))
        await self.command("cm switch default", group="200")
        a, _ = await self.turn("back in A")
        self.assertEqual(self.state(a).scope.profile, (await self.active())["key"])
        self.assertTrue((await self.active())["legacy"])

    async def test_native_history_new_profile_restoration_and_unseen_group(self):
        first, old_req = await self.turn("OLD_NATIVE", finish=True)
        umo_b = "adapter-a:GroupMessage:200"
        legacy_b = await self.manager.new_conversation(umo_b, content=[{"role": "user", "content": "LEGACY_B"}])
        old_cid = old_req.conversation.cid
        await self.command("cm new")
        a, fresh = await self.turn("FRESH", finish=True)
        self.assertNotEqual(fresh.conversation.cid, old_cid)
        self.assertNotIn("OLD_NATIVE", json.dumps(fresh.contexts))
        b, new_b = await self.turn("FRESH_B", group="200")
        self.assertNotEqual(new_b.conversation.cid, legacy_b)
        self.assertNotIn("LEGACY_B", json.dumps(new_b.contexts))
        await self.command("cm switch default")
        _, restored = await self.turn("resume")
        self.assertEqual(restored.conversation.cid, old_cid)
        self.assertIn("OLD_NATIVE", json.dumps(restored.contexts))
        _, restored_b = await self.turn("resume B", group="200")
        self.assertEqual(restored_b.conversation.cid, legacy_b)
        self.assertIn("LEGACY_B", json.dumps(restored_b.contexts))

    async def test_astrbot_new_stays_inside_active_profile(self):
        await self.command("cm new")
        profile = await self.active()
        e, first = await self.turn("before", finish=True)
        new_cid = await self.manager.new_conversation(e.unified_msg_origin)
        _, fresh = await self.turn("after")
        self.assertEqual(fresh.conversation.cid, new_cid)
        await self.command("cm switch default")
        await self.turn("elsewhere", finish=True)
        await self.command("cm switch "+profile["short_id"])
        _, restored = await self.turn("back")
        self.assertEqual(restored.conversation.cid, new_cid)
        owned = await self.plugin.engine.profile("native_owned", profile["key"])
        self.assertEqual({r["cid"] for r in owned}, {first.conversation.cid, new_cid})

    async def test_stale_tools_are_revoked_even_after_switching_back(self):
        event, _ = await self.turn("old request")
        await self.cards(event, "OLD_")
        await self.command("cm new")
        for result in (await self.plugin.search_memory(event, ""),
                       await self.plugin.get_personal_context(event, "111111"),
                       await self.plugin.update_bot_context(event, 1, content="BAD")):
            self.assertIn("档案已切换", result)
            self.assertNotIn("OLD_", result)
        await self.command("cm switch default")
        self.assertIn("档案已切换", await self.plugin.get_bot_context(event))

    async def test_late_reply_and_send_stay_in_origin_profile(self):
        old, old_req = await self.turn("old unfinished")
        await self.command("cm new")
        current, new_req = await self.turn("new request")
        await self.plugin.record_llm_response(old, response("LATE_OLD_REPLY"))
        await old.send(chain("LATE_OLD_REPLY"))
        self.manager.save(old_req, "LATE_OLD_REPLY")
        self.assertNotIn("LATE_OLD_REPLY", await self.plugin.search_memory(current, "LATE_OLD_REPLY"))
        self.assertNotIn("LATE_OLD_REPLY", self.manager.rows[new_req.conversation.cid].history)
        await self.command("cm switch default")
        restored, req = await self.turn("read old")
        self.assertIn("LATE_OLD_REPLY", await self.plugin.search_memory(restored, "LATE_OLD_REPLY"))
        self.assertIn("LATE_OLD_REPLY", json.dumps(req.contexts))

    async def test_delete_confirmation_protection_and_cleanup(self):
        await self.command("cm new")
        doomed = await self.active()
        event, req = await self.turn("DELETE_ME", finish=True)
        await self.cards(event, "DELETE_")
        self.assertIn("不能删除", await self.command("cm del "+doomed["short_id"]+" confirm"))
        await self.command("cm switch default")
        self.assertIn("不可撤销", await self.command("cm del "+doomed["short_id"]))
        self.assertFalse(self.plugin.engine.catalog.rows[doomed["key"]]["deleted"])
        path = self.plugin.engine.catalog.file(doomed["key"])
        self.assertTrue(path.exists())
        text = await self.command("cm del "+doomed["short_id"]+" confirm")
        self.assertIn("已删除", text)
        self.assertFalse(path.exists())
        self.assertNotIn(req.conversation.cid, self.manager.rows)
        self.assertNotIn(doomed["short_id"], await self.command("cm list"))
        self.assertIn("不能删除", await self.command("cm del default confirm"))
        self.assertIn("找不到", await self.command("cm switch "+doomed["short_id"]))
        # A late callback must not recreate a deleted file or use default.
        await self.plugin.record_llm_response(event, response("LATE_DELETED_REPLY"))
        self.assertFalse(path.exists())
        current, _ = await self.turn("current")
        self.assertNotIn("LATE_DELETED_REPLY", await self.plugin.search_memory(current, "LATE_DELETED_REPLY"))

    async def test_native_delete_failure_is_retryable_without_touching_other_sessions(self):
        await self.command("cm new")
        doomed = await self.active()
        _, doomed_req = await self.turn("doomed")
        await self.command("cm switch default")
        _, kept = await self.turn("keep")
        original = self.manager.delete_conversation
        with patch.object(self.manager, "delete_conversation", side_effect=RuntimeError("failure")):
            text = await self.command("cm del "+doomed["short_id"]+" confirm")
        self.assertIn("未清理", text)
        self.assertIn(kept.conversation.cid, self.manager.rows)
        self.assertIn("已清理", await self.command("cm del "+doomed["short_id"]+" confirm"))
        self.assertNotIn(doomed_req.conversation.cid, self.manager.rows)
        self.assertIn(kept.conversation.cid, self.manager.rows)

    async def test_restart_preserves_profile_selection_cards_and_conversation(self):
        await self.command("cm new")
        selected = await self.active()
        event, req = await self.turn("persist", finish=True)
        await self.cards(event, "SAVED_")
        old = self.plugin.engine
        await old.close()
        self.plugin.engine = PLUGIN.Engine(old.path, old.settings, old.embedding, old.warn)
        self.assertEqual((await self.active())["key"], selected["key"])
        fresh, restored = await self.turn("after restart")
        self.assertEqual(restored.conversation.cid, req.conversation.cid)
        self.assertIn("persist", json.dumps(restored.contexts))
        self.assertIn("SAVED_PERSON", await self.plugin.get_personal_context(fresh, "111111"))
        progress = await self.plugin.engine.db("conversation_progress", self.state(fresh).scope,
                                              self.state(fresh).conversation, "111111")
        self.assertEqual(progress["rounds"], 1)

    async def test_new_profile_personal_cadence_starts_fresh_and_switch_back_restores(self):
        first, _ = await self.turn("seed")
        await self.cards(first, "ONE_")
        loaded, _ = await self.turn("first load", finish=True)
        old_state = self.state(loaded)
        await self.command("cm new")
        new, _ = await self.turn("new")
        progress = await self.plugin.engine.db("conversation_progress", self.state(new).scope,
                                              self.state(new).conversation, "111111")
        self.assertEqual(progress["rounds"], 0)
        self.assertIsNone(progress["loaded_round"])
        await self.command("cm switch default")
        back, req = await self.turn("back")
        self.assertEqual(self.state(back).automatic["personal_context"], "interval_wait")
        self.assertEqual(self.state(back).conversation, old_state.conversation)

    async def test_account_and_adapter_cannot_select_anothers_profile(self):
        await self.command("cm new")
        selected = await self.active()
        for platform, bot in (("adapter-b", "999999"), ("adapter-a", "888888")):
            self.assertEqual((await self.active(platform, bot))["short_id"], "default")
            with self.assertRaises(ValueError):
                await self.plugin.engine.profile("switch", platform, bot, selected["short_id"])
        event, _ = await self.turn("check")
        with self.assertRaises(ValueError):
            await self.plugin.engine.db("recent", replace(self.state(event).scope, bot="888888"), 10)

    async def test_route_failure_stops_request_and_keeps_previous_history(self):
        old, old_req = await self.turn("kept", finish=True)
        await self.command("cm new")
        with patch.object(self.manager, "new_conversation", side_effect=RuntimeError("private")):
            event, req = await self.turn("cannot route")
        self.assertTrue(event.stopped)
        self.assertEqual(req.contexts, [])
        self.assertIsNone(self.state(event))
        self.assertIn("kept", self.manager.rows[old_req.conversation.cid].history)

    async def test_command_requires_supported_native_manager_before_creating(self):
        before = await self.active()
        del self.context.conversation_manager
        self.assertIn("没有 AstrBot", await self.command("cm new"))
        self.assertEqual((await self.active())["key"], before["key"])

    async def test_profile_name_collision_validation_and_pagination(self):
        await self.command("cm new")
        first = await self.active()
        await self.command("cm rename "+first["short_id"]+" Friendly")
        await self.command("cm new")
        second = await self.active()
        self.assertIn("冲突", await self.command("cm rename "+second["short_id"]+" friendly"))
        self.assertIn("冲突", await self.command("cm rename "+second["short_id"]+" "+first["short_id"]))
        for _ in range(20):
            await self.plugin.engine.profile("new", "adapter-a", "999999")
        self.assertIn("1/2", await self.command("cm list"))
        self.assertIn("2/2", await self.command("cm list 2"))
        self.assertIn("页码", await self.command("cm list 0"))
        self.assertIn("页码", await self.command("cm list abc"))

    async def test_background_index_rows_and_writes_keep_profile_identity(self):
        old, _ = await self.turn("old indexed")
        old_profile = await self.active()
        await self.command("cm new")
        new, _ = await self.turn("new indexed")
        new_profile = await self.active()
        batches = []
        for _ in range(2):
            batches += await self.plugin.engine.db("pending", "model", [], True)
        identities = {r["_profile"] for r in batches}
        self.assertIn("", identities)
        self.assertIn(new_profile["key"], identities)
        for row in batches:
            await self.plugin.engine.db("put_vector", row["id"], "model", [1.0, 0.0], _profile=row["_profile"])
        # Colliding integer memory IDs in different files cannot overwrite vectors.
        with self.plugin.engine.store.connect() as db:
            self.assertGreater(db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0], 0)
        store = self.plugin.engine.profile_stores[new_profile["key"]]
        with store.connect() as db:
            self.assertGreater(db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0], 0)

    async def test_retention_covers_inactive_profiles(self):
        old, _ = await self.turn("old")
        await self.command("cm new")
        named, _ = await self.turn("named")
        named_key = (await self.active())["key"]
        await self.command("cm switch default")
        await self.plugin.engine.db("purge", time.time()+10)
        for store in (self.plugin.engine.store, self.plugin.engine.profile_stores[named_key]):
            with store.connect() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    async def test_switch_during_semantic_search_discards_old_results(self):
        self.config["semantic_search"] = {"enabled": True, "provider_id": "embed"}
        await self.turn("PRIVATE_OLD_EVIDENCE")
        event, _ = await self.turn("query")
        started, release = asyncio.Event(), asyncio.Event()
        async def delayed(*args):
            started.set()
            await release.wait()
            return [1.0, 0.0]
        with patch.object(self.plugin.engine, "embed", side_effect=delayed):
            task = asyncio.create_task(self.plugin.search_memory(event, "PRIVATE_OLD_EVIDENCE", semantic=True))
            await asyncio.wait_for(started.wait(), 2)
            await self.command("cm new")
            release.set()
            result = await task
        self.assertNotIn("PRIVATE_OLD_EVIDENCE", result)
        self.assertIn("未提供旧设置", result)

    async def test_queued_card_update_cannot_write_after_switch(self):
        event, _ = await self.turn("card")
        await self.cards(event, "KEPT_")
        state = self.state(event)
        await state.lock.acquire()
        task = asyncio.create_task(self.plugin.update_bot_context(event, 1, content="STALE_OVERWRITE"))
        await asyncio.sleep(0)
        await self.command("cm new")
        state.lock.release()
        result = await task
        self.assertIn("档案已切换", result)
        self.assertEqual(self.plugin.engine.store.bot_card(scope(), time.time())["content"], "KEPT_BOT")

    async def test_partial_file_deletion_can_be_retried_by_id(self):
        await self.command("cm new")
        doomed = await self.active()
        await self.turn("saved")
        path = self.plugin.engine.catalog.file(doomed["key"])
        await self.command("cm switch default")
        catalog = self.plugin.engine.catalog
        with patch.object(catalog, "deletion_files", side_effect=OSError("locked")):
            result = await self.command("cm del "+doomed["short_id"]+" confirm")
        self.assertIn("未完成", result)
        self.assertTrue(path.exists())
        self.assertIn("找不到", await self.command("cm switch "+doomed["short_id"]))
        self.assertIn("已删除", await self.command("cm del "+doomed["short_id"]+" confirm"))
        self.assertFalse(path.exists())

    async def test_early_routing_precedes_persona_and_preserves_later_hook_additions(self):
        old, original = await self.turn("old", finish=True)
        original_cid = original.conversation.cid
        await self.command("cm new")
        event = CommandEvent("new question", source="early-routing")
        event.is_at_or_wake_command = False
        req = request(json.loads(self.manager.rows[original_cid].history))
        req.conversation = copy.deepcopy(self.manager.rows[original_cid])
        await self.plugin.route_profile_request(event, req)
        self.assertNotEqual(req.conversation.cid, original_cid)
        self.assertEqual(req.contexts, [])
        selected = req.conversation.cid
        # Simulate persona processing between the two hooks.
        req.system_prompt = "Persona selected after native routing"
        req.contexts.append({"role": "assistant", "content": "Persona opening dialogue"})
        req.extra_user_content_parts.append(PLUGIN.TextPart(text="Other current attachment"))
        await self.plugin.assemble_context(event, req)
        self.assertEqual(req.conversation.cid, selected)
        self.assertEqual(req.system_prompt, "Persona selected after native routing")
        self.assertIn("Persona opening dialogue", json.dumps(req.contexts))
        self.assertIn("Other current attachment", "".join(p.text for p in req.extra_user_content_parts))

    async def test_concurrent_observers_pin_event_only_once(self):
        event = CommandEvent("ordinary", source="concurrent-observers")
        event.is_at_or_wake_command = False
        original = self.plugin.engine.profile
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def delayed(method, *args, **kwargs):
            calls.append(method)
            started.set()
            await release.wait()
            return await original(method, *args, **kwargs)
        with patch.object(self.plugin.engine, "profile", side_effect=delayed):
            first = asyncio.create_task(self.plugin._bind_profile(event))
            await asyncio.wait_for(started.wait(), 2)
            second = asyncio.create_task(self.plugin._bind_profile(event))
            await asyncio.sleep(0)
            release.set()
            a, b = await asyncio.gather(first, second)
        self.assertIs(a, b)
        self.assertEqual(calls, ["active"])


