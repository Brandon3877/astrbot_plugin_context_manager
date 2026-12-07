"""Private QQ administrator card previews use the current profile and never edit a card."""
import time
import types
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import test_adapter
from test_adapter import PLUGIN, Plain, request
from test_memory import scope
from test_v190 import CommandEvent


class PrivateCardEvent(CommandEvent):
    def __init__(self, text, **kwargs):
        super().__init__(text, group="", user="777777", **kwargs)
        self.private = True

    def chain_result(self, chain):
        return types.SimpleNamespace(chain=chain)


class CardCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await test_adapter.AdapterTests.asyncSetUp(self)
        self.config.update(personal_context={"enabled": True}, group_context={"enabled": True})
        self.engine = self.plugin.engine

    asyncTearDown = test_adapter.AdapterTests.asyncTearDown

    async def run_command(self, event):
        replies = [result async for result in self.plugin.manage_profiles(event)]
        self.assertTrue(event.stopped)
        self.assertTrue(event.get_extra(PLUGIN.PREFIX + "control"))
        self.assertTrue(all(result.stopped for result in replies))
        return [result.text for result in replies]

    def forwarded_text(self, event, target):
        self.assertEqual(len(event.delivered), 1)
        node, = event.delivered[0].chain
        self.assertIn(target, node.name)
        self.assertEqual(node.uin, event.get_self_id())
        part, = node.content
        self.assertIsInstance(part, Plain)
        return part.text

    async def seed_person(self, values, stamp=None, expected=0):
        return await self.engine.db("personal_card", scope(), "123456", stamp or time.time(), 14, 90,
                                    values=values, expected_revision=expected)

    async def test_forwards_complete_personal_sections_while_updates_and_autoload_are_off(self):
        text = "  火锅\n[CQ:at,qq=all] <tag>&\n" + "字" * 4000 + "  "
        await self.seed_person({"confirmed": text, "current_work": "line 1\n\nline 3", "tentative": "?"})
        event = PrivateCardEvent("cm card user 123456")
        self.assertEqual(await self.run_command(event), [])
        self.assertEqual(self.forwarded_text(event, "123456"), "confirmed:\n" + text
                         + "\n\ncurrent_work:\nline 1\n\nline 3\n\ntentative:\n?")
        await self.plugin.record_group_message(event)
        req = request()
        await self.plugin.assemble_context(event, req)
        self.assertIsNone(event.get_extra(PLUGIN.PREFIX + "recall"))
        self.assertEqual([tool.name for tool in req.func_tool.tools], ["unrelated_tool"])
        self.assertEqual(await self.engine.db("search", scope(), "", 10), [])

    async def test_group_card_is_the_exact_requested_body_in_the_active_profile(self):
        target = replace(scope(), group="333333")
        body = "  周一\n\n[CQ:image,file=fake] & <猫>  "
        await self.engine.db("group_card", scope(), time.time(), content="different group", expected_revision=0)
        await self.engine.db("group_card", target, time.time(), content=body, expected_revision=0)
        event = PrivateCardEvent("cm card group 333333")
        self.assertEqual(await self.run_command(event), [])
        self.assertEqual(self.forwarded_text(event, "333333"), body)
        fresh = await self.engine.profile("new", target.platform, target.bot)
        blank = PrivateCardEvent("cm card group 333333")
        self.assertIn("没有", (await self.run_command(blank))[0])
        self.assertFalse(blank.delivered)
        new_scope = replace(target, profile=fresh["key"], profile_epoch=fresh["epoch"])
        await self.engine.db("group_card", new_scope, time.time(), content="new profile", expected_revision=0)
        active = PrivateCardEvent("cm card group 333333")
        await self.run_command(active)
        self.assertEqual(self.forwarded_text(active, "333333"), "new profile")
        await self.engine.profile("switch", target.platform, target.bot, "default")
        restored = PrivateCardEvent("cm card group 333333")
        await self.run_command(restored)
        self.assertEqual(self.forwarded_text(restored, "333333"), body)

    async def test_denied_and_invalid_commands_do_not_open_the_archive(self):
        group = CommandEvent("cm card user 123456")
        other_platform = PrivateCardEvent("cm card user 123456")
        other_platform.platform = "other"
        ambiguous = PrivateCardEvent("cm card user 123456")
        ambiguous.group = "100"
        with patch.object(self.engine, "profile", new_callable=AsyncMock) as profile, \
             patch.object(self.engine, "db", new_callable=AsyncMock) as db:
            for event in (group, other_platform, ambiguous, PrivateCardEvent("cm card user 123456", admin=False),
                          *(PrivateCardEvent("cm card " + args) for args in
                            ("", "user", "group 0", "user １２", "group  -12", "bot 123", "group 123 extra",
                             "del 123", "user 123 update"))):
                with self.subTest(text=event.text):
                    self.assertTrue(await self.run_command(event))
                    self.assertFalse(event.delivered)
            for kind, command in (("personal_context", "user 123456"), ("group_context", "group 100")):
                self.config[kind]["enabled"] = False
                self.assertIn("未启用", (await self.run_command(PrivateCardEvent("cm card " + command)))[0])
                self.config[kind]["enabled"] = True
            self.config["basic"] = {"group_ids": ["100"]}
            self.assertIn("启用范围", (await self.run_command(PrivateCardEvent("cm card group 200")))[0])
            self.config["basic"]["enabled"] = False
            self.assertIn("未启用", (await self.run_command(PrivateCardEvent("cm card user 123456")))[0])
            profile.assert_not_awaited()
            db.assert_not_awaited()

    async def test_personal_preview_hides_expired_text_without_changing_any_row(self):
        now = time.time()
        await self.seed_person({"confirmed": "useful", "tentative": "old draft"}, stamp=now-20*86400)
        def row():
            with self.engine.store.connect() as db:
                return tuple(db.execute("SELECT * FROM personal_cards").fetchone())
        before = row()
        event = PrivateCardEvent("cm card user 123456")
        await self.run_command(event)
        self.assertEqual(self.forwarded_text(event, "123456"), "confirmed:\nuseful")
        self.assertEqual(row(), before)
        self.config["personal_context"]["retention_days"] = 10
        expired = PrivateCardEvent("cm card user 123456")
        self.assertIn("没有", (await self.run_command(expired))[0])
        self.assertFalse(expired.delivered)
        self.assertEqual(row(), before)

    async def test_missing_member_and_account_isolation(self):
        await self.seed_person({"confirmed": "belongs to another account"})
        for method, value in (("get_self_id", "888888"), ("get_platform_id", "adapter-b")):
            event = PrivateCardEvent("cm card user 123456")
            with patch.object(event, method, return_value=value):
                self.assertIn("没有", (await self.run_command(event))[0])
            self.assertFalse(event.delivered)
        empty = PrivateCardEvent("cm card user 333333")
        self.assertIn("没有", (await self.run_command(empty))[0])
        self.assertFalse(empty.delivered)

    async def test_lookup_and_forward_errors_do_not_return_the_body_as_a_normal_message(self):
        await self.seed_person({"confirmed": "PRIVATE-CONTENT"})
        event = PrivateCardEvent("cm card user 123456")
        event.fail_send = True
        reply, = await self.run_command(event)
        self.assertIn("转发失败", reply)
        self.assertNotIn("PRIVATE-CONTENT", reply)
        event = PrivateCardEvent("cm card user 123456")
        with patch.object(self.engine, "db", side_effect=RuntimeError("PRIVATE-CONTENT")):
            reply, = await self.run_command(event)
        self.assertIn("读取", reply)
        self.assertNotIn("PRIVATE-CONTENT", reply)
        self.assertFalse(event.delivered)

    async def test_disabled_during_lookup_discards_prepared_text(self):
        read = self.engine.db
        async def then_disable(*args):
            body = await read(*args)
            self.config["personal_context"]["enabled"] = False
            return body
        await self.seed_person({"confirmed": "PRIVATE-CONTENT"})
        event = PrivateCardEvent("cm card user 123456")
        with patch.object(self.engine, "db", side_effect=then_disable):
            self.assertIn("变更", (await self.run_command(event))[0])
        self.assertFalse(event.delivered)
