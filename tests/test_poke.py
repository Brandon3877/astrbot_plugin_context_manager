"""Offline poke serialization using AstrBot 4.13.2's notice/component shape."""

import types
import unittest

import test_adapter as adapter

PLUGIN = adapter.PLUGIN


class Poke:
    def __init__(self, qq=0, id=77):
        self.qq = qq
        self.id = id  # Animation identifier, never a recipient QQ ID.
        self.type = "Poke:poke"


def poke_event(sender="111111", target="222222", source="poke", raw=True):
    event = adapter.Event("", source=source, user=sender)
    event.components = [Poke(target)]
    if raw:
        event.message_obj.raw_message = {
            "post_type": "notice", "notice_type": "notify", "sub_type": "poke",
            "user_id": int(sender), "target_id": int(target), "group_id": 100,
            "self_id": 999999,
        }
    return event


class PokeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = adapter.AdapterTests.asyncSetUp
    asyncTearDown = adapter.AdapterTests.asyncTearDown

    async def rows(self, query=""):
        return await self.plugin.engine.db(
            "search", PLUGIN.Scope("adapter-a", "999999", "100", (), 999), query, 100,
        )

    async def test_member_to_member_is_recorded_once_with_direction_and_searchable_target(self):
        event = poke_event()
        await self.plugin.record_group_message(event)
        await self.plugin.record_group_message(event)
        rows = await self.rows("222222")
        self.assertEqual(len(rows), 1)
        self.assertIn("sender_qq=111111", rows[0]["text"])
        self.assertIn("target_qq=222222", rows[0]["text"])
        self.assertIn("target_is_bot=false", rows[0]["text"])
        self.assertEqual(rows[0]["user_id"], "111111")
        self.assertEqual(rows[0]["reply_to"], "")
        self.assertEqual(rows[0]["role"], "user")

    async def test_user_to_bot_and_bot_to_user_are_distinguished(self):
        await self.plugin.record_group_message(poke_event(target="999999", source="to-bot"))
        await self.plugin.record_group_message(poke_event(sender="999999", source="from-bot"))
        rows = await self.rows()
        to_bot = next(r for r in rows if r["source_id"] == "in:to-bot")
        from_bot = next(r for r in rows if r["source_id"] == "in:from-bot")
        self.assertIn("target_qq=999999; target_is_bot=true", to_bot["text"])
        self.assertIn("sender_qq=999999; target_qq=222222; target_is_bot=false", from_bot["text"])
        self.assertEqual(from_bot["user_id"], "999999")
        self.assertEqual(from_bot["role"], "assistant")
        self.assertEqual(from_bot["reply_to"], "")
        await self.plugin.record_group_message(adapter.Event("echo", source="echo", user="999999"))
        self.assertEqual(len(await self.rows()), 2)

    async def test_original_notice_wins_over_rewritten_components_and_sender(self):
        event = poke_event()
        event.user = "333333"
        event.components = [adapter.Plain("Someone poked the bot"), Poke("999999")]
        await self.plugin.record_group_message(event)
        row = (await self.rows())[0]
        self.assertEqual(row["user_id"], "111111")
        self.assertEqual(row["name"], "111111")
        self.assertIn("target_qq=222222; target_is_bot=false", row["text"])
        self.assertNotIn("Someone poked the bot", row["text"])

    async def test_raw_only_notice_and_component_only_poke(self):
        raw_only = poke_event(source="raw")
        raw_only.components = []
        component_only = poke_event(target="333333", source="component", raw=False)
        await self.plugin.record_group_message(raw_only)
        await self.plugin.record_group_message(component_only)
        rows = await self.rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(any("target_qq=222222" in r["text"] for r in rows))
        self.assertTrue(any("target_qq=333333" in r["text"] for r in rows))

    async def test_missing_target_never_uses_animation_id_or_defaults_to_bot(self):
        for i, target in enumerate([0, None, "", True, "unknown", "0"]):
            event = adapter.Event("", source=f"missing-{i}")
            event.components = [Poke(target, id=999999)]
            await self.plugin.record_group_message(event)
        rows = await self.rows()
        self.assertEqual(len(rows), 6)
        for row in rows:
            self.assertIn("target_qq=unknown; target_is_bot=unknown", row["text"])
            self.assertNotIn("target_qq=999999", row["text"])

    async def test_raw_missing_fields_use_component_and_event_only_when_available(self):
        event = poke_event()
        del event.message_obj.raw_message["target_id"]
        del event.message_obj.raw_message["user_id"]
        await self.plugin.record_group_message(event)
        self.assertIn("sender_qq=111111; target_qq=222222", (await self.rows())[0]["text"])
        event = adapter.Event("", source="no-identities", user="")
        event.message_obj.raw_message = {"post_type": "notice", "sub_type": "poke"}
        await self.plugin.record_group_message(event)
        row = next(r for r in await self.rows() if r["source_id"] == "in:no-identities")
        self.assertEqual(row["user_id"], "unknown")
        self.assertIn("sender_qq=unknown; target_qq=unknown", row["text"])

    async def test_current_poke_note_and_later_archive_history_reach_model(self):
        self.config["context"] = {"recent_group_enabled": True}
        event = poke_event()
        req = adapter.request()
        original_prompt = req.prompt
        await self.plugin.assemble_context(event, req)
        text = "\n".join(p.text for p in req.extra_user_content_parts)
        self.assertIn("这次发生的事件：\n[戳一戳", text)
        self.assertIn("target_qq=222222; target_is_bot=false", text)
        self.assertEqual(req.prompt, original_prompt)
        state = event.get_extra(PLUGIN.PREFIX + "recall")
        self.assertLessEqual(sum(PLUGIN.cost(p.text) for p in req.extra_user_content_parts), 16000)
        followup = adapter.request()
        await self.plugin.assemble_context(adapter.Event("What happened?", source="later"), followup)
        text = "\n".join(p.text for p in followup.extra_user_content_parts)
        self.assertIn("target_qq=222222; target_is_bot=false", text)
        self.assertNotIn("Current event (not historical evidence):", text)

    async def test_outgoing_event_pokes_use_bot_as_sender_after_success_only(self):
        event = adapter.Event()
        await self.plugin.record_group_message(event)
        await event.send(types.SimpleNamespace(chain=[Poke("222222")]))
        event.fail_send = True
        with self.assertRaises(RuntimeError):
            await event.send(types.SimpleNamespace(chain=[Poke("333333")]))
        rows = await self.rows("poke")
        self.assertEqual(len(rows), 1)
        self.assertIn("sender_qq=999999; target_qq=222222; target_is_bot=false", rows[0]["text"])

    async def test_literal_text_and_other_notices_are_not_misclassified(self):
        event = adapter.Event("I might poke someone [Poke]", source="plain")
        event.message_obj.raw_message = {
            "post_type": "message", "sub_type": "poke", "target_id": 999999,
        }
        await self.plugin.record_group_message(event)
        row = (await self.rows())[0]
        self.assertEqual(row["text"], "I might poke someone [Poke]")
        self.assertEqual(self.plugin._incoming_poke(event), "")

    async def test_private_disabled_and_excluded_group_pokes_are_not_recorded(self):
        event = poke_event()
        event.private = True
        await self.plugin.record_group_message(event)
        self.assertIsNone(self.plugin.engine.store)
        event.private = False
        self.config["basic"] = {"enabled": False}
        await self.plugin.record_group_message(event)
        self.assertIsNone(self.plugin.engine.store)
        self.config["basic"] = {"group_ids": ["200"]}
        await self.plugin.record_group_message(event)
        self.assertIsNone(self.plugin.engine.store)


if __name__ == "__main__":
    unittest.main()
