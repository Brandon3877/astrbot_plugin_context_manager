"""AstrBot integration. Authors: 蓝皮机Golem & ChatGPT."""

from __future__ import annotations

import copy
import asyncio
import hashlib
import json
import math
import time
import uuid
from contextvars import ContextVar

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Node, Plain
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.agent.message import TextPart
from astrbot.core.provider.provider import EmbeddingProvider

from .memory.language import HISTORY_TOOLS, language, localize_tools
from .memory.presentation import notice
from .memory.config import ConfigError, history_upgrade, parse_settings
from .memory.engine import Engine
from .memory.outgoing import ReplyArchive
from .memory.qq_events import describe_notice, message_id, qq_id, raw_event, segment_labels, short
from .memory.qq_recall import ReplyRecalls, trigger_key
from .memory.store import Scope
from .memory.profiles import ProfileError
from .memory.sessions import ProfileSessions
from .memory.text import MARKER, trim_history

NAME = "astrbot_plugin_context_manager"
PREFIX = "context_manager."
SENDING_EVENTS = ContextVar("context_manager_sending_events", default=())
TOOLS = {"cm_search_memory", "cm_read_conversation", "cm_get_user_memory", "cm_get_personal_context", "cm_update_personal_context", "cm_get_bot_context", "cm_update_bot_context", "cm_get_group_context", "cm_update_group_context"}
CARD_USAGE = "私聊查看卡片：cm card user <成员QQ号> 或 cm card group <群号>。"


class ContextManagerPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self._warnings = {}
        self._closed = False
        self._profile_locks = {}
        self.profile_sessions = ProfileSessions(self)
        self.reply_recalls = ReplyRecalls(self)
        self.engine = Engine(
            StarTools.get_data_dir(NAME) / "memory.sqlite3",
            self._settings, self._embedding, self._warn,
        )

    async def initialize(self):
        upgrade = history_upgrade(self.config)
        if upgrade:
            self.config.update(upgrade)
            try:
                if callable(save := getattr(self.config, "save_config_async", None)):
                    await save()
                elif callable(save := getattr(self.config, "save_config", None)):
                    await asyncio.to_thread(save)
            except OSError:
                self._warn("upgrade", "原生会话窗口设置已载入，但未能保存。请检查配置目录的写入权限。")
        self.engine.start()

    def _warn(self, key, message):
        now = time.monotonic()
        if now - self._warnings.get(key, -1000) >= 60:
            self._warnings[key] = now
            logger.warning("[上下文管理] " + message)

    def _settings(self):
        if self._closed:
            return None
        try:
            return parse_settings(self.config)
        except ConfigError as exc:
            self._warn("config", str(exc) + " 请修正插件配置；本插件暂不处理消息。")
            return None

    def _embedding(self, cfg):
        provider_id = cfg.get("semantic_search", "provider_id")
        if not provider_id:
            raise ValueError("Missing embedding provider ID")
        provider = self.context.get_provider_by_id(provider_id)
        if not isinstance(provider, EmbeddingProvider):
            raise ValueError("Provider is not an embedding provider")
        dimension = provider.get_dim()
        if type(dimension) is not int or not 1 <= dimension <= 16384:
            raise ValueError("Invalid embedding dimension")
        pc = provider.provider_config
        identity = {
            "provider": provider_id, "type": pc.get("type"),
            "model": pc.get("embedding_model") or getattr(provider, "model", "") or provider.get_model(),
            "endpoint": pc.get("embedding_api_base", pc.get("api_base", "")),
            "dimension": dimension, "format": 1,
        }
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return key, provider, dimension

    def _eligible(self, event, cfg):
        return bool(
            cfg and not self._closed and not event.get_extra(PREFIX + "control") and not self._is_cm_command(event)
            and event.get_platform_name() == "aiocqhttp"
            and not event.is_private_chat()
            and cfg.group_enabled(str(event.get_group_id()))
        )

    @staticmethod
    def _is_cm_command(event):
        parts = (event.get_message_str() or "").strip().split()
        return bool(getattr(event, "is_at_or_wake_command", False) and parts and parts[0] == "cm")

    def _profile_lock(self, event):
        key = (str(event.get_platform_id()), str(event.get_self_id()))
        return self._profile_locks.setdefault(key, asyncio.Lock())

    async def _bind_profile(self, event):
        lock = event.get_extra(PREFIX + "profile_lock")
        if lock is None:
            lock = asyncio.Lock()
            event.set_extra(PREFIX + "profile_lock", lock)
        async with lock:
            profile = event.get_extra(PREFIX + "profile")
            if profile is None:
                profile = await self.engine.profile("active", str(event.get_platform_id()), str(event.get_self_id()))
                event.set_extra(PREFIX + "profile", profile)
            return profile

    @filter.command("cm", priority=4000)
    async def manage_profiles(self, event: AstrMessageEvent):
        """AstrBot 管理员可在群内管理记忆档案，在私聊用 cm card 查看卡片。"""
        event.set_extra(PREFIX + "control", True)
        parts = (event.get_message_str() or "").strip().split()
        args = parts[1:] if parts and parts[0] == "cm" else []
        help_text = (
            "记忆档案（本机器人跨群共用，仅 AstrBot 管理员）\n"
            "cm new：创建并切换到空档案\n"
            "cm switch <ID或名称>：切换档案\n"
            "cm rename <ID或名称> <新名称>：重命名，不改变 ID\n"
            "cm del <ID或名称>：查看删除确认方式\n"
            "cm list [页码]：列出档案，* 为当前档案\n"
            "名称可用文字、数字、下划线、连字符，不含空白。\n"
            "请使用 AstrBot 配置的唤醒前缀（例如 /cm list）或 @ 机器人。\n"
            + CARD_USAGE
        )
        if not callable(getattr(event, "is_admin", None)) or not event.is_admin():
            text = "只有 AstrBot 管理员可以使用此指令。"
        elif args[:1] == ["card"]:
            text = await self._private_card_command(event, args[1:])
            if text is None:
                event.stop_event()
                return
        else:
            cfg = self.engine.current()
            if (not cfg or not cfg.enabled or event.get_platform_name() != "aiocqhttp"
                    or event.is_private_chat() or not cfg.group_enabled(str(event.get_group_id()))):
                text = "请在本插件已启用的 QQ 群中使用档案指令。"
            else:
                try:
                    async with self._profile_lock(event):
                        text = await self._profile_command(event, args, help_text)
                except ProfileError as exc:
                    text = str(exc)
                except Exception:
                    self._warn("profiles", "档案操作失败，请检查插件数据目录及 AstrBot 对话管理状态。")
                    text = "档案操作未完成，请用 cm list 查看当前状态；删除未清理完时可重试原确认指令。"
        result = event.plain_result(text)
        result.stop_event()
        yield result
        event.stop_event()

    async def _private_card_command(self, event, args):
        if event.get_platform_name() != "aiocqhttp" or not event.is_private_chat() or event.get_group_id():
            return "请通过 QQ 私聊机器人查看卡片。"
        if len(args) != 2 or args[0] not in {"user", "group"} or not qq_id(args[1]):
            return CARD_USAGE
        kind, target = args
        cfg = self.engine.current()
        if not cfg or not cfg.enabled:
            return "上下文管理未启用或配置无效。"
        personal = kind == "user"
        label = "个人卡片" if personal else "群聊卡片"
        if not cfg.get("personal_context" if personal else "group_context", "enabled"):
            return f"{label}未启用。"
        if not personal and not cfg.group_enabled(target):
            return "该群不在本插件的启用范围内。"

        try:
            async with self._profile_lock(event):
                profile = await self._bind_profile(event)
                scope = Scope(str(event.get_platform_id()), str(event.get_self_id()), "" if personal else target,
                              (), 0, profile=profile["key"], profile_epoch=profile["epoch"])
                if personal:
                    body = await self.engine.db("preview_personal_card", scope, target, time.time(),
                                                cfg.get("personal_context", "draft_days"),
                                                cfg.get("personal_context", "retention_days"))
                else:
                    card = await self.engine.db("group_card", scope, time.time())
                    body = card["content"]
                current = self.engine.current()
                if not current or cfg.signature != current.signature or not self.engine.profile_current(scope):
                    return "配置或记忆档案已变更，请重新查询。"
        except Exception:
            self._warn("card_lookup", "私聊卡片读取失败，请检查插件数据目录。")
            return "未能读取卡片，请稍后重试。"
        if not body:
            return f"当前档案中没有该 ID 的有效{label}。"
        node = Node(uin=scope.bot, name=f"{label} · {target}", content=[Plain(body)])
        try:
            await event.send(event.chain_result([node]))
        except Exception:
            self._warn("card_forward", "私聊卡片转发失败，请检查 QQ 协议端是否支持私聊合并转发。")
            return "卡片转发失败，请检查 QQ 协议端是否支持私聊合并转发。"
        return None

    async def _profile_command(self, event, args, help_text):
        if not args or args == ["help"]:
            return help_text
        platform, bot = str(event.get_platform_id()), str(event.get_self_id())
        action = args[0]
        if action == "list" and len(args) in (1, 2):
            try:
                page = int(args[1]) if len(args) == 2 else 1
            except ValueError:
                raise ProfileError("页码请填写正整数。")
            listing = await self.engine.profile("listing", platform, bot, page)
            lines = [f"记忆档案（跨群共用） 第 {listing['page']}/{listing['pages']} 页"]
            for row in listing["rows"]:
                mark = "*" if row["key"] == listing["active"]["key"] else " "
                lines.append(f"{mark} {row['short_id']}  {row['name']}")
            lines.append("使用 cm switch <ID或名称> 切换；cm 查看帮助。")
            return "\n".join(lines)
        if action in {"new", "switch"} and len(args) == (1 if action == "new" else 2):
            if action == "switch":
                await self.engine.profile("resolve", platform, bot, args[1])
            old = await self.engine.profile("active", platform, bot)
            await self.profile_sessions.remember(event, old)
            target = await self.engine.profile(action, platform, bot, *args[1:])
            return (f"当前档案：{target['short_id']}  {target['name']}\n"
                    "所有已启用群共享此选择；下一次请求使用该档案的记忆与独立 AstrBot 对话。"
                    "首次使用新档案为空白，切回旧档案可继续原记忆。人设仍通过 AstrBot 设置。")
        if action == "rename" and len(args) == 3:
            row = await self.engine.profile("rename", platform, bot, args[1], args[2])
            return f"已重命名：{row['short_id']}  {row['name']}（ID 和内容不变）。"
        if action == "del" and len(args) in (2, 3):
            if len(args) == 3 and args[2] != "confirm":
                raise ProfileError("确认删除请填写 cm del <ID> confirm。")
            row = await self.engine.profile("resolve", platform, bot, args[1], True)
            active = await self.engine.profile("active", platform, bot)
            if row["legacy"] or row["key"] == active["key"]:
                raise ProfileError("不能删除 default 或当前档案。请先切换到要保留的档案。")
            if len(args) == 2:
                return (f"删除 {row['short_id']}  {row['name']} 将移除该档案在所有群的消息、卡片、索引、计数及关联 AstrBot 对话。"
                        f"不可撤销，请先备份。确认请输入：cm del {row['short_id']} confirm")
            row = await self.engine.profile("delete_begin", platform, bot, row["short_id"])
            await self.engine.profile("deletion_files", row["key"])
            failed = await self.profile_sessions.delete_native(row)
            return (f"已删除档案 {row['short_id']} 的插件记忆。" +
                    (f"另有 {failed} 个 AstrBot 对话未清理，请重试 cm del {row['short_id']} confirm。" if failed else
                     "关联 AstrBot 对话已清理；其他档案不受影响。"))
        return "参数未识别。\n" + help_text

    @staticmethod
    def _poke_text(sender, target, bot):
        sender, target, bot = (qq_id(value) for value in (sender, target, bot))
        is_bot = str(target == bot).lower() if target and bot else "unknown"
        return (
            f"[Poke / 戳一戳: sender_qq={sender or 'unknown'}; "
            f"target_qq={target or 'unknown'}; target_is_bot={is_bot}]"
        )

    @staticmethod
    def _poke_notice(event):
        raw = raw_event(event)
        if raw.get("post_type") == "notice" and raw.get("sub_type") == "poke":
            return raw
        return None

    @classmethod
    def _poke_sender(cls, event):
        notice = cls._poke_notice(event)
        raw_sender = qq_id(notice.get("user_id")) if notice is not None else ""
        return raw_sender or qq_id(event.get_sender_id())

    @classmethod
    def _incoming_poke(cls, event):
        notice = cls._poke_notice(event)
        pokes = [c for c in (event.get_messages() or []) if type(c).__name__ == "Poke"]
        if notice is not None:
            target = qq_id(notice.get("target_id"))
            if not target and len(pokes) == 1:
                target = qq_id(getattr(pokes[0], "qq", None))
            # Prefer the original notice over any synthetic text from plugins.
            return cls._poke_text(cls._poke_sender(event), target, event.get_self_id())
        return " ".join(
            cls._poke_text(event.get_sender_id(), getattr(c, "qq", None), event.get_self_id())
            for c in pokes
        )

    @classmethod
    def _text(cls, chain, sender="", bot="", strip=True):
        parts = []
        for component in chain or []:
            kind = type(component).__name__
            if kind == "Plain":
                parts.append(str(component.text))
            elif kind == "At":
                parts.append(f" [@{component.qq}] ")
            elif kind == "AtAll":
                parts.append(" [@all / 全体成员] ")
            elif kind == "Face":
                parts.append(f" [Face / 表情: {short(getattr(component, 'id', ''))}] ")
            elif kind == "File" and getattr(component, "name", None):
                parts.append(f" [File / 文件: {short(component.name)}] ")
            elif kind == "Reply":
                parts.append(f" [reply:{getattr(component, 'id', '')}] ")
            elif kind == "Poke":
                parts.append(" " + cls._poke_text(sender, getattr(component, "qq", None), bot) + " ")
            else:
                parts.append(f" [{kind}] ")
        text = "".join(parts)
        return text.strip() if strip else text

    def _message(self, event, text, source, assistant=False):
        stamp = getattr(event.message_obj, "timestamp", None)
        try:
            stamp = float(stamp)
            if not math.isfinite(stamp) or not 0 <= stamp <= time.time() + 300:
                stamp = time.time()
        except (TypeError, ValueError):
            stamp = time.time()
        reply = next(
            (str(getattr(c, "id", "")) for c in (event.get_messages() or []) if type(c).__name__ == "Reply"), ""
        )
        actor = str(event.get_self_id() if assistant else event.get_sender_id())
        name = "Bot" if assistant else event.get_sender_name()
        incoming_poke = not assistant and bool(self._incoming_poke(event))
        if incoming_poke:
            actor = self._poke_sender(event) or "unknown"
            if actor != str(event.get_sender_id()):
                name = actor
            if actor == str(event.get_self_id()):
                name = "Bot"
        return {
            "platform": str(event.get_platform_id()), "bot": str(event.get_self_id()),
            "group_id": str(event.get_group_id()), "source_id": source,
            "user_id": actor,
            "name": name,
            "role": "assistant" if assistant or (incoming_poke and actor == str(event.get_self_id())) else "user",
            "ts": time.time() if assistant else stamp, "text": text,
            "profile_key": (event.get_extra(PREFIX + "profile") or {}).get("key", ""),
            "record_kind": "sent" if assistant else "incoming",
            "reply_to": "" if incoming_poke else (str(event.get_sender_id()) if assistant else reply),
        }

    async def _record_event(self, event):
        await self._bind_profile(event)
        if event.get_extra(PREFIX + "message_id") is not None:
            return event.get_extra(PREFIX + "message_id")
        poke = self._incoming_poke(event)
        raw = raw_event(event)
        user = qq_id(raw.get("user_id", event.get_sender_id()))
        notice = describe_notice(raw, user)
        if str(event.get_sender_id()) == str(event.get_self_id()) and not (poke or notice):
            return None  # Avoid duplicates if the bridge echoes the bot's own sends.
        text = notice or (
            poke if self._poke_notice(event) is not None
            else self._text(event.get_messages(), self._poke_sender(event), event.get_self_id())
        ) or (event.get_message_str() or "").strip() or segment_labels(raw)
        if not text.strip():
            return None
        source = str(getattr(event.message_obj, "message_id", "") or "")
        if raw.get("post_type") == "message":
            source = message_id(raw.get("message_id")) or source
        if not source:
            source = event.get_extra(PREFIX + "source")
            if not source:
                source = "local:" + uuid.uuid4().hex
                event.set_extra(PREFIX + "source", source)
        message = self._message(event, text, "in:" + source)
        if notice:
            event.set_extra(PREFIX + "notice", notice)
            message.update(role="event", record_kind=raw["post_type"], user_id=user or "unknown",
                           name="QQ", reply_to="", source_id="event:" + source)
            if raw.get("notice_type") == "group_recall":
                recalled = message_id(raw.get("message_id"))
                if recalled and user:
                    message.update(reply_to=recalled, source_id=f"recall:{user}:{recalled}")
        mid = await self.engine.record(message)
        if mid is not None:
            event.set_extra(PREFIX + "message_id", mid)
        return mid

    def _reply_archive(self, event):
        archive = event.get_extra(PREFIX + "reply_archive")
        if archive is None:
            archive = ReplyArchive(self, event)
            event.set_extra(PREFIX + "reply_archive", archive)
        return archive

    def _observe_sends(self, event):
        key = event.get_extra(PREFIX + "reply_key")
        cfg = self.engine.current()
        if key is None and cfg and cfg.get("basic", "recall_replies"):
            key = trigger_key(event)
            if key:
                event.set_extra(PREFIX + "reply_key", key)
        if key:
            self.reply_recalls.observe_transport(event, key)
        if getattr(event.send, "_cm_owner", None) is self and getattr(event.send_streaming, "_cm_owner", None) is self:
            return
        original_send = event.send
        original_stream = event.send_streaming
        ledger = self._reply_archive(event)

        async def archive(text, match_text=None):
            if not text or not self._eligible(event, self.engine.current()):
                return
            try:
                await ledger.record(text, "sent", match_text)
            except Exception:
                self._warn("record_send", "已发送回复的记忆保存失败，请检查磁盘空间。")

        async def observed_send(message, *args, **kwargs):
            key = event.get_extra(PREFIX + "reply_key")
            if await self.reply_recalls.suppress(event, key):
                return None
            # A failed transport must not be archived as a delivered reply.
            # Snapshot BEFORE adapters/plugins can consume or mutate the chain.
            chain = getattr(message, "chain", []) or []
            text = self._text(chain, event.get_self_id(), event.get_self_id())
            body = self._text([c for c in chain if type(c).__name__ not in {"At", "Reply"}], event.get_self_id(), event.get_self_id())
            nested = id(event) in SENDING_EVENTS.get()
            token = SENDING_EVENTS.set((*SENDING_EVENTS.get(), id(event)))
            try:
                result = await original_send(message, *args, **kwargs)
            finally:
                SENDING_EVENTS.reset(token)
            if not nested and key:
                await self.reply_recalls.receipt(event, key, result)
                if self.reply_recalls.cancelled(key):
                    return result
            if not nested and getattr(message, "type", None) not in {"reasoning", "tool_call", "tool_direct_result", "agent_stats"}:
                await archive(text, body)
            return result

        async def observed_stream(generator, *args, **kwargs):
            key = event.get_extra(PREFIX + "reply_key")
            if await self.reply_recalls.suppress(event, key):
                return None
            before = ledger.sent_count
            collected = []
            exhausted = False

            async def chunks():
                nonlocal exhausted
                async for chain in generator:
                    if await self.reply_recalls.suppress(event, key):
                        return
                    if getattr(chain, "type", None) not in {
                        "reasoning", "tool_call", "tool_direct_result", "agent_stats"
                    }:
                        collected.append(self._text(
                            getattr(chain, "chain", []), event.get_self_id(), event.get_self_id(),
                            strip=False,
                        ))
                    yield chain
                exhausted = True

            value = await original_stream(chunks(), *args, **kwargs)
            if key:
                await self.reply_recalls.receipt(event, key, value)
                if self.reply_recalls.cancelled(key):
                    return value
            if exhausted and ledger.sent_count == before:
                await archive("".join(collected))
            return value

        # Event-local wrappers compose with Smart Follow-up; no global patch.
        event.send = observed_send
        event.send_streaming = observed_stream
        observed_send._cm_owner = self
        observed_stream._cm_owner = self

    @filter.on_llm_response(priority=-100000)
    async def record_llm_response(self, event: AstrMessageEvent, response):
        """Archive final public model text, independently of the sending route."""
        if not self._eligible(event, self.engine.current()):
            return
        self._observe_sends(event)
        if await self._stop_recalled(event):
            return
        if (getattr(response, "role", "assistant") != "assistant" or getattr(response, "tools_call_name", None)
                or getattr(response, "is_chunk", False)):
            return
        # Never archive reasoning_content, tool arguments or intermediate tool calls.
        chain = getattr(getattr(response, "result_chain", None), "chain", None)
        text = self._text(chain, event.get_self_id(), event.get_self_id()) if chain else ""
        text = text or getattr(response, "completion_text", "") or ""
        if not isinstance(text, str) or not text.strip():
            return
        try:
            self.engine.start()
            await self._reply_archive(event).record(text, "llm_response")
            await self.engine.complete(event.get_extra(PREFIX + "recall"))
        except Exception:
            self._warn("record_response", "LLM 回复归档失败，请检查数据目录权限和磁盘空间。")

    @filter.on_decorating_result(priority=-100000)
    async def observe_final_delivery(self, event: AstrMessageEvent):
        """Reattach after another plugin replaces event methods; do not infer delivery."""
        if self._eligible(event, self.engine.current()):
            self._observe_sends(event)
            await self._stop_recalled(event)

    async def _stop_recalled(self, event):
        if not await self.reply_recalls.suppress(event, event.get_extra(PREFIX + "reply_key")):
            return False
        if callable(getattr(event, "stop_event", None)):
            event.stop_event()
        return True

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=3000)
    async def record_group_message(self, event: AstrMessageEvent):
        cfg = self.engine.current()
        if not self._eligible(event, cfg):
            return
        self.engine.start()
        self._observe_sends(event)
        key = self.reply_recalls.mark_recalled(event) if cfg.get("basic", "recall_replies") else None
        try:
            await self._record_event(event)
        except Exception:
            self._warn("record", "群消息记忆保存失败，请检查数据目录权限和磁盘空间。")
        if key:
            await self.reply_recalls.withdraw(event, key)

    @staticmethod
    def _filter_tools(req, allowed):
        if not req.func_tool:
            return
        # Never deactivate tools globally: another group may still need them.
        req.func_tool = copy.copy(req.func_tool)
        req.func_tool.tools = [
            tool for tool in req.func_tool.tools if tool.name not in TOOLS or allowed is True or (isinstance(allowed, set) and tool.name in allowed)
        ]

    def _compatibility_notice(self, event):
        cfg = self.context.get_config(umo=event.unified_msg_origin)
        ltm = cfg.get("provider_ltm_settings", {})
        if ltm.get("group_icl_enable") or ltm.get("active_reply", {}).get("enable"):
            self._warn(
                "native_history",
                "AstrBot 群聊记忆增强或主动回复可能重复注入历史。注意：切换群聊记忆增强开关可能重置 AstrBot 自身会话，请先备份再决定是否关闭；本插件档案独立保存。详见 README_zh.md。",
            )
        if event.get_extra("smart_followup.empty_request"):
            self._warn("followup_history", "空 @ 请求可能由智能续聊附加历史；建议关闭该插件的丰富上下文及最近 50 条补充，详见 README。")

    @filter.on_llm_request(priority=100000)
    async def route_profile_request(self, event: AstrMessageEvent, req: ProviderRequest):
        """Select native history before AstrBot applies persona and other hooks."""
        if not self._eligible(event, self.engine.current()):
            return
        self._observe_sends(event)
        if await self._stop_recalled(event):
            return
        if event.get_extra(PREFIX + "route_request") is req:
            return
        event.set_extra(PREFIX + "route_request", req)
        event.set_extra(PREFIX + "route_failed", False)
        try:
            async with self._profile_lock(event):
                profile = await self._bind_profile(event)
                active = await self.engine.profile("active", str(event.get_platform_id()), str(event.get_self_id()))
                if (profile["key"], profile["epoch"]) != (active["key"], active["epoch"]):
                    raise ProfileError("消息处理期间档案已切换，请重新发起请求。")
                await self.profile_sessions.route(event, req, profile)
        except Exception:
            # Prevent any fallback request from sending the previous profile's
            # history when routing cannot be completed.
            req.contexts = []
            req.extra_user_content_parts = []
            self._filter_tools(req, False)
            if callable(getattr(event, "stop_event", None)):
                event.stop_event()
            self._warn("profile_route", "档案对话切换失败，本次暂停，避免携带其他档案历史。")
            event.set_extra(PREFIX + "route_failed", True)
            return

    @filter.on_llm_request(priority=-100000)
    async def assemble_context(self, event: AstrMessageEvent, req: ProviderRequest):
        cfg = self.engine.current()
        eligible = self._eligible(event, cfg)
        allowed = set()
        if eligible:
            if cfg.get("retrieval", "tools_enabled"):
                allowed.update(HISTORY_TOOLS)
            if cfg.get("personal_context", "enabled"):
                allowed.add("cm_get_personal_context")
                if cfg.get("personal_context", "updates_enabled"):
                    allowed.add("cm_update_personal_context")
            if cfg.get("bot_context", "enabled"):
                allowed.add("cm_get_bot_context")
                if cfg.get("bot_context", "updates_enabled"):
                    allowed.add("cm_update_bot_context")
            if cfg.get("group_context", "enabled"):
                allowed.add("cm_get_group_context")
                if cfg.get("group_context", "updates_enabled"):
                    allowed.add("cm_update_group_context")
        self._filter_tools(req, allowed)
        if not eligible:
            return
        visible_tools = localize_tools(req, cfg)
        if event.get_extra(PREFIX + "request") is req:
            return
        event.set_extra(PREFIX + "request", req)
        event.set_extra(PREFIX + "recall", None)
        self.engine.start()
        await self.route_profile_request(event, req)
        if event.get_extra(PREFIX + "route_failed") or await self._stop_recalled(event):
            self._filter_tools(req, False)
            return
        profile = await self._bind_profile(event)
        self._observe_sends(event)
        req.extra_user_content_parts = [
            p for p in req.extra_user_content_parts if not getattr(p, "text", "").startswith(MARKER)
        ]
        manage_history = cfg.get("native_history", "enabled")
        history = req.contexts
        conversation = str(getattr(getattr(req, "conversation", None), "cid", "")
                           or getattr(req, "session_id", "") or event.unified_msg_origin)
        source = str(getattr(event.message_obj, "message_id", "") or event.get_extra(PREFIX + "source") or "")
        round_key = event.get_extra(PREFIX + "round_key")
        if not round_key:
            round_key = hashlib.sha256(source.encode()).hexdigest() if source else uuid.uuid4().hex
            event.set_extra(PREFIX + "round_key", round_key)
        if manage_history and history:
            # AstrBot saves the agent's final (trimmed) history. Preserve the
            # pre-management record before changing the outgoing copy.
            try:
                await self.engine.db(
                    "snapshot", str(event.get_platform_id()), str(event.get_self_id()),
                    str(event.get_group_id()), event.unified_msg_origin + "/" + str(conversation),
                    history, time.time(), _profile=profile["key"],
                )
            except Exception:
                self._filter_tools(req, False)
                self._warn(
                    "snapshot",
                    "首次历史备份失败，本次保留原有会话历史交由 AstrBot 处理；请检查磁盘空间和数据目录。",
                )
                return
        if manage_history:
            allowance = cfg.get("native_history", "max_tokens")
            req.contexts, native_bytes = trim_history(
                history, allowance, language(cfg), cfg.get("native_history", "trim_reserve_percent")
            )
        try:
            self._compatibility_notice(event)
            mid = await self._record_event(event)
            if mid is None:
                self._filter_tools(req, False)
                return
            days = cfg.get("storage", "retention_days")
            scope = Scope(
                str(event.get_platform_id()), str(event.get_self_id()), str(event.get_group_id()),
                cfg.shared_groups(str(event.get_group_id())), mid - 1,
                time.time() - days * 86400 if days else 0,
                profile=profile["key"], profile_epoch=profile["epoch"],
            )
            poke = self._incoming_poke(event)
            current_event = event.get_extra(PREFIX + "notice") or poke
            query = current_event or (event.get_message_str() or "").strip()
            if current_event and not (req.prompt or "").strip():
                req.prompt = current_event
                current_event = ""
            block, state = await self.engine.prepare(
                cfg, scope, req.contexts, query[:2000],
                current_event=current_event, current_user=self._poke_sender(event) if poke else str(event.get_sender_id()),
                conversation=conversation, request_key=round_key, visible_tools=visible_tools,
            )
            current = self.engine.current()
            if not current or current.signature != cfg.signature or not self.engine.profile_current(scope):
                req.contexts = []
                req.extra_user_content_parts = []
                if callable(getattr(event, "stop_event", None)):
                    event.stop_event()
                self._filter_tools(req, False)
                return
            if block:
                part = TextPart(text=block)
                # Provider-only notes stay separate from the native history policy.
                if hasattr(part, "mark_as_temp"):
                    part = part.mark_as_temp()
                req.extra_user_content_parts.append(part)
            event.set_extra(PREFIX + "recall", state)
            if cfg.get("diagnostics", "debug_logging"):
                if manage_history:
                    logger.info(
                        "[上下文管理] native_bytes=%d/%d, messages=%d->%d, automatic=%s",
                        native_bytes, allowance, len(history or []), len(req.contexts), state.automatic,
                    )
                else:
                    logger.info("[上下文管理] 原生历史由 AstrBot 管理，automatic=%s", state.automatic)
        except Exception:
            self._filter_tools(req, False)
            self._warn("assemble", "记忆检索失败，本次跳过自动补充和记忆工具。")

    async def _recall(self, event, action, **kwargs):
        if not self._eligible(event, self.engine.current()):
            return notice("Memory is disabled for this conversation.", language(self.engine.current()))
        try:
            return await self.engine.recall(event.get_extra(PREFIX + "recall"), action, **kwargs)
        except Exception:
            self._warn("tool", "记忆工具暂时不可用，请检查存储或提供商设置。")
            return notice("Memory lookup failed; do not invent missing evidence.", language(self.engine.current()))

    @filter.llm_tool(name="cm_search_memory")
    async def search_memory(self, event: AstrMessageEvent, query: str, user_id: str = "", start: str = "", end: str = "",
                            search_scope: str = "current", group_id: str = "", exclude_current_group: bool = False,
                            semantic: bool = False) -> str:
        """按原文查群消息和机器人回复，可筛 QQ、日期、群。前后文用 cm_read_conversation。

        Args:
            query(string): 空白表示同条消息须全含，紧连的 // 或更多 / 表示任选，如 猫//狗 领养。可用括号分组；'短语' 同普通词忽略大小写，"短语" 区分。留空看最近消息。
            user_id(string): 已知 QQ 号，可来自聊天或其他工具；查自己回复时填机器人 QQ。
            start(string): 起始 ISO 日期或时间，含边界；未写时区按本地，留空不限。
            end(string): 截止 ISO 日期包含当天，时间不含边界；留空不限。
            search_scope(string): current 查本群（默认），shared 查允许共享的群，group 聚焦一个允许的群。
            group_id(string): search_scope=group 时填写目标群号，可沿用结果的来源群。
            exclude_current_group(boolean): shared 时 true 可只看其他群；选择本群时保持 false。
            semantic(boolean): 默认 false 查原文；已启用嵌入时，true 可按自然语言查相近含义。
        """
        return await self._recall(event, "search", query=query, user=user_id, start=start, end=end,
                                  search_scope=search_scope, group_id=group_id, exclude_current_group=exclude_current_group,
                                  semantic=semantic)

    @filter.llm_tool(name="cm_read_conversation")
    async def read_conversation(self, event: AstrMessageEvent, memory_id: int, radius: int = 3, offset: int = 0,
                                search_scope: str = "current", group_id: str = "") -> str:
        """读取搜索结果的前后文，或继续读取被缩略的长消息。用结果中的 memory_id 和 next_offset；其他群的结果需沿用其查询范围。

        Args:
            memory_id(int): 结果中的 memory_id，是插件消息编号。
            radius(int): 前后各取几条，0–5，默认 3；0 只读目标消息。
            offset(int): 0 从头完整读取；继续长消息时沿用 next_offset。
            search_scope(string): current 查本群（默认），shared 查允许共享的群，group 聚焦一个允许的群。
            group_id(string): search_scope=group 时填写目标群号，可沿用结果的来源群。
        """
        return await self._recall(event, "around", mid=memory_id, radius=radius, offset=offset,
                                  search_scope=search_scope, group_id=group_id)

    @filter.llm_tool(name="cm_get_user_memory")
    async def get_user_memory(self, event: AstrMessageEvent, user_id: str, query: str = "", start: str = "", end: str = "",
                              search_scope: str = "current", group_id: str = "", exclude_current_group: bool = False,
                              limit: int = 50, cursor: str = "", semantic: bool = False) -> str:
        """查看某人最近说了什么，或搜索他的旧消息。query 留空可直接取最近 50 条原话并翻页，不需要关键词；也可用机器人 QQ 找自己的回复。

        Args:
            user_id(string): 已知 QQ 号，可来自聊天或其他工具；查自己回复时填机器人 QQ。
            query(string): 空白表示同条消息须全含，紧连的 // 或更多 / 表示任选，如 猫//狗 领养。可用括号分组；'短语' 同普通词忽略大小写，"短语" 区分。留空看最近消息。
            start(string): 起始 ISO 日期或时间，含边界；未写时区按本地，留空不限。
            end(string): 截止 ISO 日期包含当天，时间不含边界；留空不限。
            search_scope(string): current 查本群（默认），shared 查允许共享的群，group 聚焦一个允许的群。
            group_id(string): search_scope=group 时填写目标群号，可沿用结果的来源群。
            exclude_current_group(boolean): shared 时 true 可只看其他群；选择本群时保持 false。
            limit(int): 无关键词时想取的条数，默认 50，受单次结果上限限制。
            cursor(string): 用本轮 next_cursor 续页，成员、日期和范围保持一致；留空从最新开始。
            semantic(boolean): 默认 false 查原文；已启用嵌入时，true 可按自然语言查相近含义。
        """
        return await self._recall(event, "user", query=query, user=user_id, start=start, end=end,
                                  search_scope=search_scope, group_id=group_id, exclude_current_group=exclude_current_group,
                                  limit=limit, cursor=cursor, semantic=semantic)

    async def _personal(self, event, user_id, **kwargs):
        if not self._eligible(event, self.engine.current()):
            return notice("Memory is disabled for this conversation.", language(self.engine.current()))
        return await self.engine.personal(event.get_extra(PREFIX + "recall"), user_id, **kwargs)

    @filter.llm_tool(name="cm_get_personal_context")
    async def get_personal_context(self, event: AstrMessageEvent, user_id: str, offset: int = 0) -> str:
        """读取这个 QQ 的完整个人卡，了解这位成员的偏好、近况和成绩。各群共用。

        Args:
            user_id(string): 已知 QQ 号，可来自聊天或其他工具；查自己回复时填机器人 QQ。
            offset(int): 0 读取完整卡片；也接受旧调用传入的字符偏移。
        """
        return await self._personal(event, user_id, offset=offset)

    @filter.llm_tool(name="cm_update_personal_context")
    async def update_personal_context(self, event: AstrMessageEvent, user_id: str, expected_revision: int,
                                      confirmed: str = "", current_work: str = "", tentative: str = "",
                                      clear: bool = False) -> str:
        """维护成员的跨群个人卡。对方提到能改变下次建议、或值得以后再问的事实，就顺手调用本工具保存，再回答眼前的问题；夹在求助里的偏好也算。就读学校、在用机型、特别爱吃的食物、考试或赛事成绩，随口提一次就够；报喜时用结果替换备考计划。保留事实，把对能力或性格的猜测略过。用完整卡和当前版本提交要留的全部栏目（省略即删除）。每项写成几个词；有用旧项留下，流水账、引文、过期和重复项可随时删，卡满先整理。对方要求忘记就移除。普通闲聊、假设、借用的物品和群专用称呼不用写。

        Args:
            user_id(string): 已知 QQ 号，可来自聊天或其他工具；查自己回复时填机器人 QQ。
            expected_revision(int): 完整读取或本轮完整载入的版本；确认没有卡片时填 0。
            confirmed(string): 长期仍有用的本人事实或偏好。只填想留下的短条。
            current_work(string): 值得以后再问的进展或实际成绩；只留现状，本次求助细节可略过。
            tentative(string): 值得稍后核实才填，每行一条。假设、随口一说或他人的事留空。
            clear(boolean): true 且正文全部为空时清空卡片，否则 false。
        """
        return await self._personal(event, user_id, update=True, expected_revision=expected_revision,
                                    confirmed=confirmed, current_work=current_work, tentative=tentative, clear=clear)

    @filter.llm_tool(name="cm_get_bot_context")
    async def get_bot_context(self, event: AstrMessageEvent, offset: int = 0) -> str:
        """读取机器人的完整全局卡片，查看各群通用的查找方法和资料入口。独立于跨群历史开关。

        Args:
            offset(int): 0 读取完整卡片；也接受旧调用传入的字符偏移。
        """
        if not self._eligible(event, self.engine.current()):
            return notice("Memory is disabled for this conversation.", language(self.engine.current()))
        return await self.engine.bot_context(event.get_extra(PREFIX + "recall"), offset=offset)

    @filter.llm_tool(name="cm_update_bot_context")
    async def update_bot_context(self, event: AstrMessageEvent, expected_revision: int,
                                 content: str = "", clear: bool = False) -> str:
        """创建或更新机器人的简短全局笔记，如查询某游戏应先用哪个已知网站。有实用新方法时可主动维护；先读完整卡片与版本，再合并替换。个人近况放个人卡片。

        Args:
            expected_revision(int): 完整读取或本轮完整载入的版本；确认没有卡片时填 0。
            content(string): 保留有用笔记并合并后的完整正文。
            clear(boolean): true 且正文全部为空时清空卡片，否则 false。
        """
        if not self._eligible(event, self.engine.current()):
            return notice("Memory is disabled for this conversation.", language(self.engine.current()))
        return await self.engine.bot_context(event.get_extra(PREFIX + "recall"), update=True,
                                            expected_revision=expected_revision, content=content, clear=clear)

    @filter.llm_tool(name="cm_get_group_context")
    async def get_group_context(self, event: AstrMessageEvent, offset: int = 0) -> str:
        """读取本群的完整群卡，了解群内称呼、惯例和固定活动。

        Args:
            offset(int): 0 读取完整卡片；也接受旧调用传入的字符偏移。
        """
        if not self._eligible(event, self.engine.current()):
            return notice("Memory is disabled for this conversation.", language(self.engine.current()))
        return await self.engine.group_context(event.get_extra(PREFIX + "recall"), offset=offset)

    @filter.llm_tool(name="cm_update_group_context")
    async def update_group_context(self, event: AstrMessageEvent, expected_revision: int,
                                   content: str = "", clear: bool = False) -> str:
        """本群明确了昵称对应、常玩游戏、固定活动或新约定时，就顺手更新群卡。本群专用的称呼和安排只写群卡。个人设备、口味和一次约局略过。读完整卡与版本，或沿用本轮载入的卡。写短条，如“周日 20:00 桌游”。保留有效旧项，随时用现行安排替换旧说法、删除闲聊和重复项，满卡也可腾位。只留结论，省去改动经过和原话。

        Args:
            expected_revision(int): 完整读取或本轮完整载入的版本；确认没有卡片时填 0。
            content(string): 完整群卡，用短条目保留有效昵称、惯例与活动，过时或无用项可省略。
            clear(boolean): true 且正文全部为空时清空卡片，否则 false。
        """
        if not self._eligible(event, self.engine.current()):
            return notice("Memory is disabled for this conversation.", language(self.engine.current()))
        return await self.engine.group_context(event.get_extra(PREFIX + "recall"), update=True,
                                              expected_revision=expected_revision, content=content, clear=clear)

    async def terminate(self):
        self._closed = True
        await self.engine.close()
