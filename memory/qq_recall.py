"""Link OneBot send receipts to the exact incoming group message."""

import asyncio
import time
from collections import OrderedDict, defaultdict
from collections.abc import Mapping

from .language import choose, language
from .profiles import RECEIPT_TTL
from .qq_events import message_id, qq_id, raw_event


def trigger_key(event, *, recall=False):
    raw = raw_event(event)
    if recall:
        if raw.get("post_type") != "notice" or raw.get("notice_type") != "group_recall":
            return None
    elif raw.get("post_type", "message") != "message" or raw.get("message_type", "group") != "group":
        return None
    bot, group = qq_id(event.get_self_id()), qq_id(event.get_group_id())
    if not bot or not group or event.is_private_chat() or event.get_platform_name() != "aiocqhttp":
        return None
    if qq_id(raw.get("self_id", bot)) != bot or qq_id(raw.get("group_id", group)) != group:
        return None
    author = qq_id(raw.get("user_id", event.get_sender_id()))
    # A notice has its own AstrBot UUID. Only raw.message_id names the recalled message.
    source = raw.get("message_id") if recall else raw.get("message_id", getattr(event.message_obj, "message_id", None))
    mid = message_id(source)
    if not mid or not author or author == bot:
        return None
    return str(event.get_platform_id()), bot, group, author, mid


class ReplyRecalls:
    def __init__(self, plugin):
        self.plugin = plugin
        self.recalled = OrderedDict()

    def enabled(self, key):
        cfg = self.plugin.engine.current()
        return bool(cfg and cfg.group_enabled(key[2]) and cfg.get("basic", "recall_replies"))

    def cancelled(self, key):
        if key is None or key not in self.recalled:
            return False
        return time.monotonic() - self.recalled[key] < RECEIPT_TTL and self.enabled(key)

    async def suppress(self, event, key):
        """Log a real suppression once even if several hooks see the same reply."""
        if not self.cancelled(key):
            return False
        if not event.get_extra("context_manager.suppression_logged"):
            event.set_extra("context_manager.suppression_logged", True)
            await self._record_action(event, key, "stop")
        return True

    async def _record_action(self, event, key, action, profile_key=None, *, attempted=0, unconfirmed=0):
        platform, bot, group, author, trigger = key
        try:
            if profile_key is None:
                profile_key = (await self.plugin._bind_profile(event))["key"]
            lang = language(self.plugin.engine.current())
            if action == "stop":
                outcome = choose(lang, "停止发送尚未发出的回复。", "stopped a pending reply.")
            else:
                outcome = choose(
                    lang,
                    f"尝试撤回 {attempted} 条已发回复。协议端正常返回 {attempted - unconfirmed} 条，失败或未确认 {unconfirmed} 条。",
                    f"requested withdrawal of {attempted} sent message{'s' if attempted != 1 else ''}. "
                    f"The bridge returned normally for {attempted - unconfirmed} and failed to confirm {unconfirmed}.",
                )
            text = choose(
                lang,
                f"[自动撤回] 原消息被撤回后，机器人按同步撤回设置{outcome}"
                "这样能避免回复脱离原文被误用，也方便更正后重发。原消息的撤回原因未知。",
                f"[Automatic reply recall] Once the original message was recalled, the bot automatically {outcome} "
                "This helps prevent out-of-context use and allows corrections. The reason for the original recall is unknown.",
            )
            await self.plugin.engine.record({
                "platform": platform, "bot": bot, "group_id": group, "profile_key": profile_key,
                "source_id": f"auto_recall:{author}:{trigger}:{action}",
                "role": "event", "record_kind": "auto_recall", "user_id": bot, "name": "Context Manager",
                "reply_to": trigger, "recalled_author": author, "ts": time.time(),
                "text": f"{text} [author_qq={author}; qq_message_id={trigger}]",
            })
        except Exception:
            self.plugin._warn("recall_history", "自动撤回说明写入群聊档案失败。")

    def mark_recalled(self, event):
        key = trigger_key(event, recall=True)
        if not key or not self.enabled(key):
            return
        # Set the cancellation flag before the first await. An adapter may still
        # be converting media or waiting for its send receipt in another task.
        now = time.monotonic()
        self.recalled[key] = now
        self.recalled.move_to_end(key)
        while self.recalled and (len(self.recalled) > 4096 or now - next(iter(self.recalled.values())) >= RECEIPT_TTL):
            self.recalled.popitem(last=False)
        return key

    async def receipt(self, event, key, result):
        if not key or not isinstance(result, Mapping):
            return
        if result.get("status") == "failed" or result.get("retcode", 0) != 0:
            return
        data = result.get("data", result)
        reply = message_id(data.get("message_id")) if isinstance(data, Mapping) else ""
        if not reply or reply == key[4] or not self.enabled(key):
            return
        seen = event.get_extra("context_manager.sent_qq_ids")
        if seen is None:
            seen = set()
            event.set_extra("context_manager.sent_qq_ids", seen)
        if reply in seen:
            return
        seen.add(reply)
        try:
            profile = await self.plugin._bind_profile(event)
            await self.plugin.engine.profile("save_receipt", key, reply, profile["key"])
        except Exception:
            self.plugin._warn("receipt", "回复 ID 保存失败，可能无法同步撤回。")
            if self.cancelled(key):
                await self._withdraw_batch(event, key, None, [reply])
            return
        # Either the notice claims this row or this late receipt does.
        if self.cancelled(key):
            await self.withdraw(event, key)

    async def withdraw(self, event, key):
        try:
            replies = await self.plugin.engine.profile("take_receipts", key, time.time() - RECEIPT_TTL)
        except Exception:
            self.plugin._warn("recall_lookup", "已停止后续回复，读取已发回复 ID 失败。")
            return
        batches = defaultdict(list)
        for profile_key, reply in replies:
            batches[profile_key].append(reply)
        for profile_key, batch in batches.items():
            await self._withdraw_batch(event, key, profile_key, batch)

    async def _withdraw_batch(self, event, key, profile_key, replies):
        results = await asyncio.gather(*(self._delete(event, key, reply) for reply in replies))
        attempts = [result for result in results if result is not None]
        if attempts:
            # Claimed batches are disjoint. A late send may produce a separate batch.
            await self._record_action(event, key, "withdraw:" + min(replies), profile_key,
                                      attempted=len(attempts), unconfirmed=attempts.count(False))

    async def _delete(self, event, key, reply):
        if not self.enabled(key):
            return
        try:
            result = await asyncio.wait_for(
                event.bot.call_action("delete_msg", message_id=int(reply), self_id=key[1]), timeout=10
            )
            if isinstance(result, Mapping) and (result.get("status") == "failed" or result.get("retcode", 0) != 0):
                raise ValueError("OneBot rejected the recall")
            return True
        except Exception:
            self.plugin._warn("recall_delivery", "机器人回复撤回失败，可能超时或协议端不支持。")
            return False

    def observe_transport(self, event, key):
        # AstrBot's aiocqhttp send() discards the action result. Supply a
        # receipt-aware client only to this event's send_message invocation.
        original = getattr(event, "send_message", None)
        if not callable(original) or getattr(original, "_cm_owner", None) is self:
            return

        async def send_message(bot, *args, **kwargs):
            return await original(ReceiptClient(bot, self, event, key), *args, **kwargs)

        send_message._cm_owner = self
        event.send_message = send_message


class ReceiptClient:
    """Observe ordinary and merged-forward sends without patching a shared CQHttp client."""

    def __init__(self, bot, recalls, event, key):
        self.bot, self.recalls, self.event, self.key = bot, recalls, event, key

    def __getattr__(self, name):
        return getattr(self.bot, name)

    async def send_group_msg(self, **params):
        return await self._send(self.bot.send_group_msg, params)

    async def call_action(self, action, **params):
        if action in ("send_group_msg", "send_group_forward_msg", "send_msg"):
            return await self._send(self.bot.call_action, params, action)
        return await self.bot.call_action(action, **params)

    async def _send(self, send, params, *args):
        if (str(params.get("group_id")) != self.key[2]
                or str(params.get("self_id", self.key[1])) != self.key[1]):
            return await send(*args, **params)
        if await self.recalls.suppress(self.event, self.key):
            return None
        result = await send(*args, **params)
        await self.recalls.receipt(self.event, self.key, result)
        return result
