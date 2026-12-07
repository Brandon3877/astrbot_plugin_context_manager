"""Offline group-card isolation, revision, budget and adapter regressions."""

from result_helpers import parse_result

import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import test_adapter
from test_adapter import Event, request
from test_memory import message, scope
from memory.config import parse_settings
from memory.engine import Engine
from memory.store import Store
from memory.text import clean_history, cost


class GroupCardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.raw = {"retrieval": {"automatic_enabled": False},
                    "group_context": {"enabled": True, "updates_enabled": True}}
        self.engine = Engine(Path(self.temp.name)/"archive.sqlite3", lambda: parse_settings(self.raw),
                             lambda _: None, lambda *args: None)

    async def asyncTearDown(self):
        await self.engine.close()
        self.temp.cleanup()

    async def prepare(self, selected=None, allowance=16000, user="111111"):
        return await self.engine.prepare(self.engine.current(), selected or scope(), [], "", allowance, current_user=user)

    async def test_same_group_shared_by_members_other_group_bot_adapter_isolated(self):
        self.raw["cross_group"] = {"enabled": True}
        _, block, state = await self.prepare(scope(shared=None))
        created = parse_result(await self.engine.group_context(state, update=True, content="QQ 111111 is called potato here; regular topic: Stardew."))
        self.assertEqual(created["group_id"], "100")
        _, _, other_member = await self.prepare(scope(shared=None), user="222222")
        self.assertIn("potato", await self.engine.group_context(other_member))
        for isolated in (replace(scope(shared=None), group="200"), replace(scope(), bot="888888"), replace(scope(), platform="b")):
            _, _, state = await self.prepare(isolated)
            card = parse_result(await self.engine.group_context(state))["group_context"]
            self.assertEqual(card["content"], "")
            self.assertEqual(card["revision"], 0)

    async def test_auto_loading_is_current_group_only_and_optional(self):
        _, _, state = await self.prepare()
        await self.engine.group_context(state, update=True, content="Local alias: potato = QQ 111111")
        _, block, _ = await self.prepare()
        self.assertNotIn("Local alias:", block)
        self.raw["group_context"]["automatic_enabled"] = True
        _, block, _ = await self.prepare()
        self.assertIn("Local alias:", block)
        _, block, _ = await self.prepare(replace(scope(shared=None), group="200"))
        self.assertNotIn("Local alias:", block)

    async def test_caps_and_corrected_independent_card_writes(self):
        self.raw.update(personal_context={"enabled":True,"updates_enabled":True},bot_context={"enabled":True,"updates_enabled":True})
        _, _, state = await self.prepare(allowance=32000)
        bad = parse_result(await self.engine.group_context(state, update=True, content="中"*601))
        self.assertIn("601 字符", bad["status"])
        self.assertEqual(parse_result(await self.engine.group_context(state, update=True, content="retry"))["status"], "ok")
        self.assertEqual(parse_result(await self.engine.bot_context(state, update=True, content="Use official documentation"))["status"],"ok")
        _, _, fresh = await self.prepare()
        self.assertEqual(parse_result(await self.engine.group_context(fresh, update=True, expected_revision=1, content="中"*600))["characters"],600)

    async def test_concurrent_revision_noop_and_clear_only_selected_group(self):
        _, _, a = await self.prepare()
        _, _, b = await self.prepare()
        output=await asyncio.gather(self.engine.group_context(a,update=True,content="A"),self.engine.group_context(b,update=True,content="B"))
        self.assertEqual(sorted(parse_result(r)["status"] for r in output),["ok","revision_conflict"])
        card=await self.engine.db("group_card",scope(),10000000)
        _, _, a=await self.prepare()
        same=parse_result(await self.engine.group_context(a,update=True,expected_revision=1,content=card["content"]))
        self.assertEqual(same["status"],"unchanged")
        other=replace(scope(),group="200")
        _, _, b=await self.prepare(other)
        await self.engine.group_context(b,update=True,content="Different group")
        _, _, a=await self.prepare()
        cleared=parse_result(await self.engine.group_context(a,update=True,expected_revision=1,clear=True))
        self.assertEqual(cleared["revision"],2)
        store=Store(self.engine.path)
        self.assertEqual(store.group_card(scope(),10000000)["content"],"")
        self.assertEqual(store.group_card(other,10000000)["content"],"Different group")

    async def test_group_feature_alone_and_revocation_preserves_data(self):
        self.raw["retrieval"]["tools_enabled"]=False
        _, _, state=await self.prepare()
        await self.engine.group_context(state,update=True,content="Known group topic")
        self.raw["group_context"]["enabled"]=False
        self.assertIn("设置已更新",await self.engine.group_context(state))
        _, block, off=await self.prepare()
        self.assertNotIn("Known group topic",block)
        self.assertIn("未开启", await self.engine.group_context(off))
        self.raw["group_context"].update(enabled=True,updates_enabled=False)
        _, _, readonly=await self.prepare()
        self.assertIn("Known group topic",await self.engine.group_context(readonly))
        self.assertIn("暂未开启更新",await self.engine.group_context(readonly,update=True,clear=True))

    async def test_three_card_auto_loading_independent_of_native_window(self):
        self.raw.update(personal_context={"enabled":True,"automatic_enabled":True},bot_context={"enabled":True,"automatic_enabled":True})
        self.raw["group_context"].update(automatic_enabled=True,max_characters=3000)
        await self.engine.db("group_card",scope(),10000000,content="群"*3000,expected_revision=0)
        await self.engine.db("bot_card",scope(),10000000,content="方法"*300,expected_revision=0)
        import time
        await self.engine.db("personal_card",scope(),"111111",time.time(),14,90,values={"confirmed":"偏好"*500},expected_revision=0)
        for allowance in (0,100,1000,4000,8000,16000,32000):
            native,block,state=await self.prepare(allowance=allowance)
            self.assertLessEqual(sum(cost(m) for m in native),allowance)
            self.assertIn('"group_context":',block)
            self.assertIn('"bot_context":',block)
            self.assertIn('"personal_context":',block)
            self.assertIn('"omitted":false',block)

    async def test_full_long_card_and_history_cleanup(self):
        self.raw["group_context"]["max_characters"]=3000
        self.raw["context"]={"max_tokens":64000,"retrieved_max_tokens":32000}
        _, _, state=await self.prepare(allowance=64000)
        await self.engine.group_context(state,update=True,content="群"*3000)
        state.local_limit=2000
        parts,offset=[],0
        while offset is not None:
            card=parse_result(await self.engine.group_context(state,offset=offset))["group_context"]
            self.assertEqual(card["group_id"],"100")
            parts.append(card["content"])
            offset=card["next_offset"]
        self.assertEqual("".join(parts),"群"*3000)
        self.assertEqual(clean_history([
            {"role":"assistant","tool_calls":[{"id":"1","function":{"name":"cm_get_group_context"}}]},
            {"role":"tool","tool_call_id":"1","content":"old group card"}]),[])


class GroupAdapterTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_adapter.AdapterTests.asyncSetUp
    asyncTearDown=test_adapter.AdapterTests.asyncTearDown

    async def test_independent_tool_visibility_auto_loading_and_event_filters(self):
        self.config["retrieval"]={"tools_enabled":False}
        self.config["group_context"]={"enabled":True,"updates_enabled":True,"automatic_enabled":True}
        event,req=Event(),request()
        await self.plugin.assemble_context(event,req)
        self.assertEqual({t.name for t in req.func_tool.tools},{"cm_get_group_context","cm_update_group_context","unrelated_tool"})
        self.assertEqual(parse_result(await self.plugin.update_group_context(event,0,"QQ 111111 is potato in this group"))["status"],"ok")
        for group,expected in [("100",True),("200",False)]:
            later,req=Event(source=group,group=group),request()
            await self.plugin.assemble_context(later,req)
            self.assertEqual("QQ 111111 is potato" in "".join(p.text for p in req.extra_user_content_parts),expected)
        event.private=True
        self.assertIn("未开启",await self.plugin.get_group_context(event))
        self.config["basic"]={"group_ids":["200"]}
        self.assertIn("未开启",await self.plugin.get_group_context(Event()))


class GroupMigrationTests(unittest.TestCase):
    def test_schema_four_migration_preserves_all_existing_card_types_and_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"archive.sqlite3"
            store=Store(path)
            mid=store.add(message("Original evidence"))
            store.bot_card(scope(),10000000,content="Known method",expected_revision=0)
            store.personal_card(scope(),"111111",10000000,14,90,values={"confirmed":"Known preference"},expected_revision=0)
            with store.connect() as db:
                db.execute("DROP TABLE group_cards")
                db.execute("PRAGMA user_version=4")
            upgraded=Store(path)
            self.assertEqual(upgraded.search(scope(),"Original",10)[0]["id"],mid)
            self.assertEqual(upgraded.bot_card(scope(),10000000)["content"],"Known method")
            self.assertEqual(upgraded.personal_card(scope(),"111111",10000001,14,90)["sections"],{"confirmed":"Known preference"})
            self.assertEqual(upgraded.group_card(scope(),10000000)["revision"],0)
            checks=iter([True,False])
            with self.assertRaises(ValueError):
                upgraded.group_card(scope(),10000000,content="rollback",expected_revision=0,allowed=lambda:next(checks))
            self.assertEqual(upgraded.group_card(scope(),10000000)["revision"],0)
            with upgraded.connect() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],7)
