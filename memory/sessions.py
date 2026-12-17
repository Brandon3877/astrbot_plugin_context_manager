"""Keep AstrBot's native conversation history separated by memory profile."""
import json

from .profiles import ProfileError


class ProfileSessions:
    def __init__(self, plugin):
        self.plugin = plugin

    def manager(self):
        manager = getattr(self.plugin.context, "conversation_manager", None)
        required = ("get_curr_conversation_id", "get_conversation", "new_conversation", "switch_conversation")
        return manager if manager and all(callable(getattr(manager, name, None)) for name in required) else None

    async def remember(self, event, profile):
        manager = self.manager()
        if not manager:
            raise ProfileError("此运行方式没有 AstrBot 对话管理接口，暂不能新建或切换档案。请使用受支持的内置聊天流程。")
        umo = event.unified_msg_origin
        cid = await manager.get_curr_conversation_id(umo)
        if cid:
            conversation = await manager.get_conversation(umo, cid)
            if conversation is None:
                return
            if getattr(conversation, "user_id", umo) != umo:
                raise ProfileError("AstrBot 对话来源不匹配，请先检查会话设置。")
            info = await self.plugin.engine.profile("session_info", profile["key"], umo, cid)
            if info["owner"] == profile["key"] or (not info["owner"] and info["route"] in ("", profile["key"])):
                await self.plugin.engine.profile("bind", profile["key"], umo, cid)

    async def route(self, event, req, profile):
        manager = self.manager()
        if not manager:
            if profile["legacy"]:
                return
            raise ProfileError("缺少 AstrBot 对话管理接口，本次未带入其他档案历史。")
        engine = self.plugin.engine
        umo = event.unified_msg_origin
        incoming = getattr(req, "conversation", None)
        if incoming is not None and getattr(incoming, "user_id", umo) != umo:
            raise ProfileError("AstrBot 对话来源不匹配，本次暂停。")
        cid = getattr(incoming, "cid", "") or await manager.get_curr_conversation_id(umo) or ""
        info = await engine.profile("session_info", profile["key"], umo, cid)
        # Preserve legacy native histories on first contact, including groups
        # that have not spoken since a global switch.
        if cid and not info["route"] and not info["owner"]:
            legacy = await engine.profile("default", profile["platform"], profile["bot"])
            await engine.profile("bind", legacy["key"], umo, cid, False)
            info = await engine.profile("session_info", profile["key"], umo, cid)
        # AstrBot /new stays useful within the currently selected profile.
        if cid and (info["owner"] == profile["key"] or
                    (not info["owner"] and info["route"] == profile["key"])):
            await engine.profile("bind", profile["key"], umo, cid)
            return
        target = await manager.get_conversation(umo, info["cid"]) if info["cid"] else None
        if target is None:
            target_id = await manager.new_conversation(
                umo, platform_id=str(event.get_platform_id()),
                title="CM " + profile["short_id"],
                persona_id=getattr(incoming, "persona_id", None),
            )
            target = await manager.get_conversation(umo, target_id)
            if target is None:
                raise ProfileError("AstrBot 新对话未建立，本次暂停以免混入其他档案。")
        if getattr(target, "user_id", umo) != umo:
            raise ProfileError("AstrBot 对话来源不匹配，本次暂停。")
        history = json.loads(target.history or "[]") if isinstance(target.history, str) else target.history or []
        if not isinstance(history, list):
            raise ProfileError("AstrBot 对话历史格式无效，本次暂停。")
        await engine.profile("bind", profile["key"], umo, target.cid)
        await manager.switch_conversation(umo, target.cid)
        req.conversation = target
        req.contexts = history
        # Keep prompt, persona instructions and unrelated current attachments.
        # The core saves to req.conversation.cid, including late replies.

    async def delete_native(self, profile):
        manager = self.manager()
        owned = await self.plugin.engine.profile("native_owned", profile["key"])
        if owned and (not manager or not callable(getattr(manager, "delete_conversation", None))):
            return len(owned)
        failed = 0
        for row in owned:
            try:
                # Delete exactly the sessions owned by this profile, never all
                # sessions in a group or the owner's unrelated conversations.
                await manager.delete_conversation(row["umo"], row["cid"])
                await self.plugin.engine.profile("native_removed", profile["key"], row["umo"], row["cid"])
            except Exception:
                failed += 1
        return failed

