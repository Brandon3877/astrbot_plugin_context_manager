"""Synthetic model responses, sending routes and independent bot cards; no network."""

from result_helpers import parse_result

import asyncio
import json
import sqlite3
import tempfile
import types
import unittest
from dataclasses import replace
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_adapter
from test_adapter import Event, Plain, request, PLUGIN
from test_memory import message, scope
from memory.config import parse_settings
from memory.engine import Engine
from memory.store import Store
from memory.text import cost, clean_history


def chain(text):
    return types.SimpleNamespace(chain=[Plain(text)])


def response(text, **kwargs):
    return types.SimpleNamespace(role="assistant", completion_text=text, reasoning_content="private reasoning", **kwargs)


class ReplyRecordingTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    asyncTearDown = test_adapter.AdapterTests.asyncTearDown

    async def rows(self):
        return await self.plugin.engine.db("search", PLUGIN.Scope("adapter-a", "999999", "100", (), 999), "", 100, "999999")

    async def test_response_hook_independent_of_send_route_and_recalled_by_bot_id(self):
        event = Event("Question", source="first")
        await self.plugin.record_llm_response(event, response("Earlier plugin design"))
        rows = await self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["role"], "assistant")
        self.assertEqual(rows[0]["record_kind"], "llm_response")
        self.assertNotIn("private reasoning", rows[0]["text"])
        later, req = Event("What did you say?", source="second"), request()
        await self.plugin.assemble_context(later, req)
        self.assertIn("机器人 QQ 999999", next(t.description for t in req.func_tool.tools if t.name == "cm_get_user_memory"))
        result = parse_result(await self.plugin.get_user_memory(later, "999999"))
        self.assertEqual(result["messages"][0]["text"], "Earlier plugin design")
        self.assertEqual(result["messages"][0]["record_kind"], "llm_response")

    async def test_response_then_send_marks_same_row_and_repeated_hook_does_not_duplicate(self):
        event = Event()
        reply = response("Hello there")
        await self.plugin.record_llm_response(event, reply)
        before = (await self.rows())[0]["id"]
        await event.send(chain("Hello there"))
        await self.plugin.record_llm_response(event, reply)
        rows = await self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], before)
        self.assertEqual(rows[0]["record_kind"], "sent")

    async def test_segments_before_and_after_response_are_not_double_counted(self):
        for hook_first in (True, False):
            event = Event(source=str(hook_first))
            await self.plugin.record_group_message(event)
            text = "first segment " + str(hook_first) + " second segment"
            if hook_first:
                await self.plugin.record_llm_response(event, response(text))
            await event.send(chain("first segment " + str(hook_first)))
            await event.send(chain("second segment"))
            if not hook_first:
                await self.plugin.record_llm_response(event, response(text))
        rows = await self.rows()
        self.assertEqual(len(rows), 3)  # one complete response + two actual segments
        self.assertTrue(all(r["record_kind"] == "sent" for r in rows))

    async def test_failed_delivery_keeps_only_unconfirmed_generated_text(self):
        event = Event()
        await self.plugin.record_llm_response(event, response("Generated answer"))
        event.fail_send = True
        with self.assertRaises(RuntimeError):
            await event.send(chain("Generated answer"))
        rows = await self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["record_kind"], "llm_response")

    async def test_final_hook_during_stream_archives_only_unsent_tail(self):
        event = Event()
        await self.plugin.record_group_message(event)
        await event.send(chain("first part"))
        reply = response("first part final part")
        await self.plugin.record_llm_response(event, reply)
        await event.send(chain("final part"))
        await self.plugin.record_llm_response(event, reply)
        rows = await self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["text"].strip() for r in reversed(rows)], ["first part", "final part"])
        self.assertTrue(all(r["record_kind"] == "sent" for r in rows))

    async def test_chain_mutation_and_replaced_wrappers_do_not_lose_or_duplicate_reply(self):
        event = Event()
        original = event.send
        async def consumes(message):
            await original(message)
            message.chain.clear()
        event.send = consumes
        await self.plugin.record_group_message(event)
        wrapped = event.send
        async def another_plugin(message):
            return await wrapped(message)
        event.send = another_plugin
        await self.plugin.observe_final_delivery(event)
        await event.send(chain("Survives chain consumption"))
        rows = await self.rows()
        self.assertEqual([r["text"] for r in rows], ["Survives chain consumption"])

    async def test_stream_fallback_preserves_whitespace_and_confirms_final_hook(self):
        event = Event()
        async def consumes_stream(generator, *args):
            async for item in generator:
                event.delivered.append(item)
        event.send_streaming = consumes_stream
        await self.plugin.record_group_message(event)
        async def chunks():
            yield chain("hello ")
            yield types.SimpleNamespace(chain=[Plain("hidden")], type="reasoning")
            yield chain("world")
        await event.send_streaming(chunks())
        await self.plugin.record_llm_response(event, response("hello world"))
        rows = await self.rows()
        self.assertEqual([r["text"] for r in rows], ["hello world"])

    async def test_final_result_chain_and_filters(self):
        event = Event()
        await self.plugin.record_llm_response(event, response("stale fallback", result_chain=chain("Final chain")))
        await self.plugin.record_llm_response(event, response("tool draft", tools_call_name=["search"]))
        await self.plugin.record_llm_response(event, response("intermediate chunk", is_chunk=True))
        await self.plugin.record_llm_response(event, response(""))
        private = Event(source="private")
        private.private = True
        await self.plugin.record_llm_response(private, response("Private"))
        self.config["basic"] = {"group_ids": ["200"]}
        await self.plugin.record_llm_response(Event(source="excluded"), response("Excluded"))
        self.assertEqual([r["text"] for r in await self.rows()], ["Final chain"])


class BotCardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.raw = {"retrieval": {"automatic_enabled": False}, "bot_context": {"enabled": True, "updates_enabled": True}}
        self.engine = Engine(Path(self.temp.name)/"memory.sqlite3", lambda: parse_settings(self.raw), lambda _: None, lambda *args: None)

    async def asyncTearDown(self):
        await self.engine.close()
        self.temp.cleanup()

    async def prepare(self, selected=None, allowance=16000):
        return await self.engine.prepare(self.engine.current(), selected or scope(), [], "", allowance, current_user="111111")

    async def test_global_card_independent_of_user_cards_and_cross_search(self):
        _, block, first = await self.prepare()
        written = parse_result(await self.engine.bot_context(first, update=True, content="Game lookup: start with the official wiki."))
        self.assertEqual(written["revision"], 1)
        _, _, other = await self.prepare(replace(scope(), group="200"))
        read = parse_result(await self.engine.bot_context(other))
        self.assertIn("official wiki", read["bot_context"]["content"])
        self.assertEqual(read["bot_context"]["source_group_id"], "100")
        for isolated in (replace(scope(), platform="b"), replace(scope(), bot="888888")):
            _, _, state = await self.prepare(isolated)
            self.assertEqual(parse_result(await self.engine.bot_context(state))["bot_context"]["revision"], 0)

    async def test_auto_toggle_each_request_independent_of_native_window(self):
        _, _, state = await self.prepare()
        await self.engine.bot_context(state, update=True, content="资料入口" * 140)
        _, block, _ = await self.prepare()
        self.assertNotIn("资料入口资料入口", block)
        self.raw["bot_context"]["automatic_enabled"] = True
        for allowance in (0, 100, 1000, 4000, 8000, 16000):
            native, block, state = await self.prepare(allowance=allowance)
            self.assertLessEqual(sum(cost(m) for m in native), allowance)
            self.assertIn("资料入口" * 140, block)
        _, block, _ = await self.prepare(replace(scope(), group="200"))
        self.assertIn("资料入口资料入口", block)

    async def test_unicode_cap_and_independent_card_updates(self):
        self.raw["personal_context"] = {"enabled": True, "updates_enabled": True}
        _, _, state = await self.prepare()
        bad = parse_result(await self.engine.bot_context(state, update=True, content="中" * 601))
        self.assertIn("601 字符", bad["status"])
        self.assertEqual(parse_result(await self.engine.bot_context(state, update=True, content="ok"))["status"], "ok")
        self.assertEqual(parse_result(await self.engine.personal(state, "111111", update=True, confirmed="Prefers concise answers"))["status"], "ok")
        _, _, fresh = await self.prepare()
        self.assertEqual(parse_result(await self.engine.bot_context(fresh, update=True, expected_revision=1, content="中" * 600))["characters"], 600)

    async def test_revision_conflict_noop_clear_and_persistence(self):
        _, _, left = await self.prepare()
        _, _, right = await self.prepare()
        outputs = await asyncio.gather(self.engine.bot_context(left, update=True, content="A"), self.engine.bot_context(right, update=True, content="B"))
        self.assertEqual(sorted(parse_result(r)["status"] for r in outputs), ["ok", "revision_conflict"])
        saved = await self.engine.db("bot_card", scope(), 999999)
        self.assertEqual(saved["revision"], 1)
        _, _, state = await self.prepare()
        same = parse_result(await self.engine.bot_context(state, update=True, expected_revision=1, content=saved["content"]))
        self.assertEqual(same["status"], "unchanged")
        _, _, state = await self.prepare()
        clear = parse_result(await self.engine.bot_context(state, update=True, expected_revision=1, clear=True))
        self.assertEqual(clear["revision"], 2)
        reopened = Store(self.engine.path)
        self.assertEqual(reopened.bot_card(scope(), 999999)["content"], "")
        self.assertEqual(reopened.bot_card(scope(), 999999)["revision"], 2)

    async def test_switch_off_revokes_and_preserves_and_history_tools_independent(self):
        self.raw["retrieval"]["tools_enabled"] = False
        _, _, state = await self.prepare()
        await self.engine.bot_context(state, update=True, content="Keep a short method")
        self.raw["bot_context"]["enabled"] = False
        self.assertIn("设置已更新", await self.engine.bot_context(state))
        _, block, off = await self.prepare()
        self.assertNotIn("Keep a short method", block)
        self.assertIn("未开启", await self.engine.bot_context(off))
        self.raw["bot_context"].update(enabled=True, updates_enabled=False)
        _, _, state = await self.prepare()
        self.assertIn("Keep a short method", await self.engine.bot_context(state))
        self.assertIn("暂未开启更新", await self.engine.bot_context(state, update=True, clear=True))

    async def test_full_large_card_and_combined_autoload(self):
        self.raw["bot_context"].update(max_characters=3000, automatic_enabled=True)
        self.raw["personal_context"] = {"enabled": True, "updates_enabled": True, "automatic_enabled": True}
        self.raw["context"] = {"max_tokens": 64000, "retrieved_max_tokens": 32000}
        _, _, state = await self.prepare(allowance=64000)
        await self.engine.bot_context(state, update=True, content="中" * 3000)
        await self.engine.personal(state, "111111", update=True, confirmed="User preference")
        native, block, state = await self.prepare(allowance=64000)
        self.assertIn("User preference", block)
        self.assertIn('"omitted":false', block)
        self.assertLessEqual(cost(block)+sum(cost(m) for m in native),64000)
        state.local_limit = 2000
        pieces, offset = [], 0
        while offset is not None:
            reply = parse_result(await self.engine.bot_context(state, offset=offset))["bot_context"]
            pieces.append(reply["content"])
            offset = reply["next_offset"]
        self.assertEqual("".join(pieces), "中" * 3000)
        self.assertEqual(clean_history([
            {"role":"assistant","tool_calls":[{"id":"1","function":{"name":"cm_get_bot_context"}}]},
            {"role":"tool","tool_call_id":"1","content":"old card"}]),[])


class BotAdapterTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    asyncTearDown = test_adapter.AdapterTests.asyncTearDown

    async def test_tool_visibility_and_auto_injection_without_other_features(self):
        self.config["bot_context"]={"enabled":True,"updates_enabled":True,"automatic_enabled":True}
        self.config["retrieval"]={"tools_enabled":False}
        event, req=Event(source="one"),request()
        await self.plugin.assemble_context(event,req)
        self.assertEqual({t.name for t in req.func_tool.tools},{"cm_get_bot_context","cm_update_bot_context","unrelated_tool"})
        self.assertEqual(parse_result(await self.plugin.update_bot_context(event,0,"Start game lookup at its official wiki"))["status"],"ok")
        other,req=Event(source="two",group="200"),request()
        await self.plugin.assemble_context(other,req)
        self.assertIn("Start game lookup","".join(p.text for p in req.extra_user_content_parts))
        self.assertIn("Start game lookup",await self.plugin.get_bot_context(other))
        other.private=True
        self.assertIn("未开启",await self.plugin.get_bot_context(other))


class MigrationTests(unittest.TestCase):
    def test_schema_three_additive_upgrade_and_cancelled_bot_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"archive.sqlite3"
            # A real schema-3 fixture, with no record_kind column or bot_cards.
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript('''CREATE TABLE messages(
                    id INTEGER PRIMARY KEY, platform TEXT NOT NULL, bot TEXT NOT NULL,
                    group_id TEXT NOT NULL, source_id TEXT NOT NULL, user_id TEXT NOT NULL,
                    name TEXT NOT NULL, role TEXT NOT NULL, ts REAL NOT NULL,
                    text TEXT NOT NULL, reply_to TEXT NOT NULL DEFAULT '',
                    eligible_key TEXT NOT NULL DEFAULT '', local_time TEXT NOT NULL DEFAULT '',
                    UNIQUE(platform,bot,group_id,source_id));
                    CREATE TABLE personal_cards(platform TEXT NOT NULL,bot TEXT NOT NULL,user_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,updated_at REAL NOT NULL,content TEXT NOT NULL,
                    PRIMARY KEY(platform,bot,user_id));''')
                db.execute("INSERT INTO messages VALUES(1,'adapter-a','999999','100','old','111111','User','user',10000000,'kept','','','saved-local-time')")
                content=json.dumps({"confirmed":{"text":"kept card","source_group_id":"100","updated_at":10000000}})
                db.execute("INSERT INTO personal_cards VALUES('adapter-a','999999','111111',1,10000000,?)",[content])
                db.execute("PRAGMA user_version=3")
            upgraded=Store(path)
            row=upgraded.search(scope(),"",10)[0]
            self.assertEqual(row["id"],1)
            self.assertEqual(row["record_kind"],"legacy")
            self.assertEqual(row["local_time"],"saved-local-time")
            self.assertEqual(upgraded.personal_card(scope(),"111111",10000001,14,90)["sections"],{"confirmed":"kept card"})
            checks=iter([True,False])
            with self.assertRaises(ValueError):
                upgraded.bot_card(scope(),10000000,content="rollback",expected_revision=0,allowed=lambda:next(checks))
            self.assertEqual(upgraded.bot_card(scope(),10000000)["revision"],0)
