"""OneBot notice archive and linked QQ reply recalls, using local fakes only."""

import asyncio
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_adapter
from test_adapter import Event, PLUGIN, request
from test_memory import scope
from test_v140 import chain, response


def notice(kind, source="notice", **fields):
    raw = dict(post_type="notice", notice_type=kind, group_id=100, self_id=999999, user_id=111111)
    raw.update(fields)
    event = Event("", source=source, group=str(raw["group_id"]), user=str(raw["user_id"]))
    event.components = []
    event.message_obj.raw_message = raw
    return event


class NoticeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    asyncTearDown = test_adapter.AdapterTests.asyncTearDown

    async def rows(self):
        return await self.plugin.engine.db("search", scope(), "", 100)

    async def test_membership_moderation_requests_and_generic_notices(self):
        cases = [
            ("group_decrease", {"sub_type": "leave"}, "主动退群"),
            ("group_decrease", {"sub_type": "kick", "operator_id": 222222}, "operator_qq=222222"),
            ("group_decrease", {"sub_type": "kick_me", "user_id": 999999}, "机器人被移出群聊"),
            ("group_increase", {"sub_type": "invite"}, "受邀入群"),
            ("group_admin", {"sub_type": "unset"}, "取消群管理员"),
            ("group_ban", {"sub_type": "ban", "duration": 120}, "duration_seconds=120"),
            ("group_ban", {"sub_type": "lift_ban", "user_id": 0}, "target=all_members"),
            ("group_upload", {"file": {"name": "menu.txt", "url": "SECRET"}}, "menu.txt"),
            ("group_card", {"card_old": "A", "card_new": "B"}, "old=A; new=B"),
            ("notify", {"sub_type": "honor", "honor_type": "talkative"}, "honor=talkative"),
            ("custom", {"secret": "SECRET"}, "notice=custom"),
            ("", {"post_type": "request", "request_type": "group", "sub_type": "add",
                  "flag": "SECRET", "comment": "SECRET"}, "申请入群"),
        ]
        for number, (kind, fields, expected) in enumerate(cases):
            event = notice(kind, str(number), **fields)
            await self.plugin.record_group_message(event)
            row = (await self.rows())[0]
            self.assertIn(expected, row["text"])
            self.assertNotIn("SECRET", row["text"])
            self.assertEqual(row["role"], "event")
            self.assertEqual(row["record_kind"], fields.get("post_type", "notice"))
        self.assertEqual(len(await self.rows()), len(cases))

    async def test_blank_and_raw_components_and_native_history(self):
        for index, text in enumerate(["", "   ", "\n"]):
            await self.plugin.record_group_message(Event(text, source="blank" + str(index)))
        self.assertEqual(await self.rows(), [])
        event = Event("", source="raw")
        event.message_obj.raw_message = {"post_type": "message", "message": [
            {"type": "mface", "data": {"url": "PRIVATE"}}]}
        await self.plugin.record_group_message(event)
        other = Event("", source="other")
        other.components = [type("AtAll", (), {})(), type("Face", (), {"id": 55})()]
        await self.plugin.record_group_message(other)
        rows = await self.rows()
        self.assertIn("全体成员", rows[0]["text"])
        self.assertIn("55", rows[0]["text"])
        self.assertEqual(rows[1]["text"], "[mface]")
        keep = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "url"}}]},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "x", "function": {"name": "other"}}]},
                {"role": "tool", "tool_call_id": "x", "content": ""}]
        native = [{"role": "user", "content": " \n"}, {"role": "user", "content": [
            {"type": "text", "text": PLUGIN.MARKER + "old"}]}] + keep
        self.assertEqual(PLUGIN.trim_history(native, 10000)[0], keep)

    async def test_notice_visible_now_and_in_recent_context_without_generating_a_wake(self):
        self.config["context"] = {"recent_group_enabled": True}
        event = notice("group_decrease", sub_type="kick", operator_id=222222)
        req = request()
        await self.plugin.record_group_message(event)
        await self.plugin.assemble_context(event, req)
        self.assertIn("被移出群聊", req.extra_user_content_parts[0].text)
        self.assertFalse(getattr(event, "is_at_or_wake_command", False))
        later = request()
        await self.plugin.assemble_context(Event(source="later"), later)
        text = later.extra_user_content_parts[0].text
        self.assertIn("member_qq=111111", text)
        self.assertIn("operator_qq=222222", text)

    async def test_notice_only_request_has_one_nonblank_prompt(self):
        event = notice("group_increase", sub_type="approve")
        req = request()
        req.prompt = ""
        await self.plugin.assemble_context(event, req)
        self.assertIn("获准入群", req.prompt)
        self.assertEqual(req.extra_user_content_parts, [])

    async def test_recall_uses_real_target_id_and_keeps_the_original(self):
        await self.plugin.record_group_message(Event("original", source="-42"))
        for uuid in ("synthetic-id-1", "synthetic-id-2"):
            await self.plugin.record_group_message(notice("group_recall", uuid, message_id=-42, operator_id=123))
        recall, original = await self.rows()
        self.assertEqual(original["text"], "original")
        self.assertIn("qq_message_id=-42", recall["text"])
        self.assertIn("author_qq=111111", recall["text"])
        self.assertIn("operator_qq=123", recall["text"])
        self.assertIn(f"recalled_memory_id={original['id']}", recall["text"])


class Bridge:
    def __init__(self):
        self.sent = []
        self.deletes = []
        self.gate = None
        self.started = asyncio.Event()
        self.reject = set()

    async def send_group_msg(self, group_id, message):
        self.sent.append((group_id, message))
        mid = -700 - len(self.sent)
        self.started.set()
        if self.gate:
            await self.gate.wait()
        return {"message_id": mid}

    async def call_action(self, action, **params):
        if action == "delete_msg":
            self.deletes.append((params["self_id"], params["message_id"]))
            if params["message_id"] in self.reject:
                raise RuntimeError("simulated expired message")
            return None
        if action == "send_group_forward_msg":
            return {"data": {"message_id": "840"}, "status": "ok", "retcode": 0}
        raise AssertionError(action)


class SendEvent(Event):
    """Match the installed adapter: send() and send_message() discard the QQ result."""
    def __init__(self, bot, source, group="100", user="111111"):
        super().__init__("question", source, group, user)
        self.bot = bot
        self.message_obj.raw_message = {"post_type": "message", "message_type": "group",
                                        "message_id": int(source), "user_id": user, "group_id": group}
        self.stopped = False

    def stop_event(self):
        self.stopped = True

    async def send(self, message):
        await self.send_message(bot=self.bot, message_chain=message, session_id=self.group, is_group=True)

    @classmethod
    async def send_message(cls, bot, message_chain, session_id, is_group):
        if message_chain.chain[0].text == "forward":
            await bot.call_action("send_group_forward_msg", group_id=session_id, messages=[])
        else:
            await bot.send_group_msg(group_id=int(session_id), message=message_chain.chain[0].text)


class RecallTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await test_adapter.AdapterTests.asyncSetUp(self)
        self.config["basic"] = {"recall_replies": True}
        self.bot = Bridge()

    asyncTearDown = test_adapter.AdapterTests.asyncTearDown

    async def question(self, source="-42", **kwargs):
        event = SendEvent(self.bot, source, **kwargs)
        await self.plugin.record_group_message(event)
        return event

    async def recall(self, source=-42, **extra):
        event = notice("group_recall", message_id=source, **extra)
        event.bot = self.bot
        await self.plugin.record_group_message(event)

    async def test_option_defaults_off_and_has_no_effect_on_delivery(self):
        self.config.clear()
        event = await self.question()
        await event.send(chain("first"))
        await self.recall()
        await event.send(chain("second"))
        self.assertEqual(len(self.bot.sent), 2)
        self.assertEqual(self.bot.deletes, [])

    async def test_recall_before_reply_stops_all_send_paths_and_completion(self):
        event = await self.question()
        await self.plugin.assemble_context(event, request())
        await self.recall(operator_id=222222)
        await self.plugin.record_llm_response(event, response("suppressed"))
        await self.plugin.observe_final_delivery(event)
        await event.send(chain("suppressed"))
        self.assertTrue(event.stopped)
        self.assertFalse(event.get_extra(PLUGIN.PREFIX + "recall").completed)
        self.assertFalse(self.bot.sent)
        self.assertFalse(self.bot.deletes)
        rows = await self.plugin.engine.db("search", scope(), "", 10)
        self.assertTrue(all(row["role"] != "assistant" for row in rows))

    async def test_recall_before_processing_and_direct_send_result(self):
        await self.recall()
        queued = await self.question()
        await self.plugin.assemble_context(queued, request())
        self.assertTrue(queued.stopped)
        await queued.send(chain("too late"))
        self.assertEqual(self.bot.sent, [])
        event = Event(source="35")
        event.bot = self.bot
        async def direct_send(message):
            return {"message_id": 777}
        event.send = direct_send
        await self.plugin.record_group_message(event)
        self.assertEqual(await event.send(chain("ok")), {"message_id": 777})
        await self.recall(35)
        self.assertEqual(self.bot.deletes, [("999999", 777)])

    async def test_interleaved_replies_forward_and_duplicate_recall(self):
        a = await self.question()
        b = await self.question("12")
        await a.send(chain("one"))
        await b.send(chain("other"))
        await a.send(chain("two"))
        await a.send(chain("forward"))
        self.bot.reject.add(-701)
        await self.recall(operator_id=123)
        await self.recall(operator_id=123)
        await a.send(chain("suppressed"))
        await b.send(chain("still active"))
        self.assertCountEqual(self.bot.deletes, [("999999", -701), ("999999", -703), ("999999", 840)])
        self.assertEqual([msg for _, msg in self.bot.sent], ["one", "other", "two", "still active"])
        self.assertIs(a.bot, self.bot)
        self.assertIs(b.bot, self.bot)

    async def test_in_flight_receipt_is_withdrawn_and_stream_tail_suppressed(self):
        event = await self.question()
        self.bot.gate = asyncio.Event()
        async def stream():
            yield chain("first")
            yield chain("never")
        sending = asyncio.create_task(event.send_streaming(stream()))
        await asyncio.wait_for(self.bot.started.wait(), 2)
        await self.recall()
        self.bot.gate.set()
        await sending
        self.assertEqual(self.bot.sent, [(100, "first")])
        self.assertEqual(self.bot.deletes, [("999999", -701)])
        self.assertEqual(await self.plugin.engine.db("search", scope(), "never", 10), [])

    async def test_ignores_mismatched_group_author_bot_private_and_malformed_notices(self):
        event = await self.question()
        await event.send(chain("first"))
        await self.recall(group_id=200)
        await self.recall(user_id=222222)
        await self.recall(user_id=999999)
        await self.recall(self_id=888888)
        await self.recall(source=True)
        await self.recall(source="no-id")
        private = notice("group_recall", message_id=-42)
        private.private = True
        private.bot = self.bot
        await self.plugin.record_group_message(private)
        await event.send(chain("second"))
        self.assertEqual(len(self.bot.sent), 2)
        self.assertEqual(self.bot.deletes, [])
        self.config["basic"]["group_ids"] = ["300"]
        await self.recall()
        self.assertEqual(self.bot.deletes, [])

    async def test_links_survive_profile_switch_and_restart_and_expire(self):
        event = await self.question()
        old = await self.question("123")
        await event.send(chain("remember"))
        await old.send(chain("expired"))
        with self.plugin.engine.catalog.connect() as db:
            db.execute("UPDATE reply_receipts SET sent_at=? WHERE trigger_id='123'", (time.time()-90000,))
        await self.plugin.engine.profile("new", "adapter-a", "999999")
        await self.plugin.terminate()
        with patch.object(PLUGIN.StarTools, "get_data_dir", return_value=Path(self.temp.name)):
            self.plugin = PLUGIN.ContextManagerPlugin(self.context, self.config)
        await self.recall()
        await self.recall(123)
        self.assertEqual(self.bot.deletes, [("999999", -701)])

    async def test_failed_send_and_missing_receipt_do_not_guess_a_reply_id(self):
        event = await self.question()
        with patch.object(self.bot, "send_group_msg", side_effect=RuntimeError("send failed")):
            with self.assertRaises(RuntimeError):
                await event.send(chain("failed"))
        with patch.object(self.bot, "send_group_msg", return_value=None):
            await event.send(chain("missing"))
        await self.recall()
        self.assertFalse(self.bot.deletes)
