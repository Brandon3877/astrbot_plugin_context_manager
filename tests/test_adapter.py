"""Exercise the plugin hooks against narrow, offline AstrBot interface doubles."""

from result_helpers import parse_result

import importlib
import json
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class Plain:
    def __init__(self, text):
        self.text = text


class At:
    def __init__(self, qq):
        self.qq = qq


class TextPart:
    def __init__(self, text):
        self.text = text

    def model_dump(self):
        return {"type": "text", "text": self.text}


class FakeStar:
    def __init__(self, context):
        self.context = context


class FakeEmbeddingProvider:
    provider_config = {"id": "embed", "type": "test", "embedding_model": "test", "embedding_dimensions": 2}
    model = "test"

    def get_dim(self):
        return 2

    def get_model(self):
        return self.model

    async def get_embedding(self, text):
        return [1.0, 0.0]


class Filter:
    EventMessageType = types.SimpleNamespace(GROUP_MESSAGE="group")

    def __getattr__(self, name):
        def factory(*args, **kwargs):
            def decorate(function):
                function.offline_registration = (name, args, kwargs)
                return function
            return decorate
        return factory


def load_plugin():
    names = [
        "astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.message_components", "astrbot.api.provider",
        "astrbot.api.star", "astrbot.core", "astrbot.core.agent",
        "astrbot.core.agent.message", "astrbot.core.provider", "astrbot.core.provider.provider",
    ]
    modules = {name: types.ModuleType(name) for name in names}
    modules["astrbot.api"].AstrBotConfig = dict
    modules["astrbot.api"].logger = logging.getLogger("offline-context-manager")
    modules["astrbot.api.event"].AstrMessageEvent = object
    modules["astrbot.api.event"].filter = Filter()
    modules["astrbot.api.message_components"].Node = types.SimpleNamespace
    modules["astrbot.api.message_components"].Plain = Plain
    modules["astrbot.api.provider"].ProviderRequest = object
    modules["astrbot.api.star"].Star = FakeStar
    modules["astrbot.api.star"].Context = object
    modules["astrbot.api.star"].StarTools = types.SimpleNamespace(get_data_dir=lambda name: Path("."))
    modules["astrbot.core.agent.message"].TextPart = TextPart
    modules["astrbot.core.provider.provider"].EmbeddingProvider = FakeEmbeddingProvider
    package = types.ModuleType("cm_offline")
    package.__path__ = [str(ROOT)]
    modules["cm_offline"] = package
    with patch.dict(sys.modules, modules):
        return importlib.import_module("cm_offline.main")


PLUGIN = load_plugin()


class Event:
    def __init__(self, text="星露谷", source="trigger", group="100", user="111111"):
        self.text = text
        self.group = group
        self.user = user
        self.components = [Plain(text)]
        self.message_obj = types.SimpleNamespace(message_id=source, timestamp=time_now())
        self.extra = {}
        self.private = False
        self.platform = "aiocqhttp"
        self.unified_msg_origin = "adapter-a:GroupMessage:" + group
        self.fail_send = False
        self.delivered = []

    def get_extra(self, key, default=None):
        return self.extra.get(key, default)

    def set_extra(self, key, value):
        self.extra[key] = value

    def get_platform_name(self):
        return self.platform

    def get_platform_id(self):
        return "adapter-a"

    def get_self_id(self):
        return "999999"

    def get_group_id(self):
        return self.group

    def get_sender_id(self):
        return self.user

    def get_sender_name(self):
        return "Nickname"

    def is_private_chat(self):
        return self.private

    def get_message_str(self):
        return self.text

    def get_messages(self):
        return self.components

    async def send(self, chain):
        if self.fail_send:
            raise RuntimeError("transport failure")
        self.delivered.append(chain)
        return "sent"

    async def send_streaming(self, generator):
        async for chain in generator:
            await self.send(chain)


def time_now():
    import time
    return time.time()


def request(history=None):
    return types.SimpleNamespace(
        prompt="星露谷", contexts=history or [], system_prompt="You are a group assistant.",
        extra_user_content_parts=[], image_urls=[],
        func_tool=types.SimpleNamespace(tools=[
            types.SimpleNamespace(name=name, description="test", parameters={})
            for name in sorted(PLUGIN.TOOLS) + ["unrelated_tool"]
        ]),
    )


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = {}
        self.host_settings = {"provider_ltm_settings": {"group_icl_enable": False}}
        self.provider = types.SimpleNamespace(provider_config={"max_context_tokens": 32768})
        self.context = types.SimpleNamespace(
            get_using_provider=lambda **kwargs: self.provider,
            get_provider_by_id=lambda ident: FakeEmbeddingProvider() if ident == "embed" else None,
            get_config=lambda **kwargs: self.host_settings,
        )
        with patch.object(PLUGIN.StarTools, "get_data_dir", return_value=Path(self.temp.name)):
            self.plugin = PLUGIN.ContextManagerPlugin(self.context, self.config)

    async def asyncTearDown(self):
        await self.plugin.terminate()
        self.temp.cleanup()

    async def test_hook_assembly_preserves_prompt_and_bounds_history(self):
        self.config["context"] = {"recent_group_enabled": True}
        event1 = Event("昨天玩星露谷", "first")
        await self.plugin.record_group_message(event1)
        event = Event("那是什么游戏", "second")
        await self.plugin.record_group_message(event)
        req = request([{"role": "user", "content": "month-old chatter" * 10000}])
        await self.plugin.assemble_context(event, req)
        self.assertEqual(req.prompt, "星露谷")
        self.assertIn("中间已省略", req.contexts[-1]["content"])
        self.assertEqual(len(req.extra_user_content_parts), 1)
        self.assertIn("昨天玩星露谷", "".join(p.text for p in req.extra_user_content_parts))
        self.assertNotIn("那是什么游戏", "".join(p.text for p in req.extra_user_content_parts))
        state = event.get_extra(PLUGIN.PREFIX + "recall")
        self.assertIsNotNone(state)
        self.assertLessEqual(
            PLUGIN.cost("".join(p.text for p in req.extra_user_content_parts)) + sum(PLUGIN.cost(m) for m in req.contexts),
            PLUGIN.parse_settings(self.config).get("context", "max_tokens"),
        )
        await self.plugin.assemble_context(event, req)
        self.assertEqual(len(req.extra_user_content_parts), 1)

    async def test_private_and_other_platform_tools_hidden_without_global_mutation(self):
        for private, platform in [(True, "aiocqhttp"), (False, "telegram")]:
            event = Event()
            event.private, event.platform = private, platform
            req = request()
            shared = req.func_tool
            await self.plugin.assemble_context(event, req)
            self.assertEqual([t.name for t in req.func_tool.tools], ["unrelated_tool"])
            self.assertEqual(len(shared.tools), 10)
        self.assertIsNone(self.plugin.engine.store)

    async def test_tools_disabled_and_group_filter(self):
        self.config["retrieval"] = {"tools_enabled": False}
        event = Event()
        req = request()
        await self.plugin.assemble_context(event, req)
        self.assertEqual([t.name for t in req.func_tool.tools], ["unrelated_tool"])
        self.config["basic"] = {"group_ids": ["200"]}
        self.assertIn("未开启", await self.plugin.search_memory(event, "星露谷"))

    async def test_successful_delivery_only_and_wrapper_composition(self):
        event = Event()
        observed = []
        original = event.send

        async def other_plugin_send(chain):
            observed.append("called")
            return await original(chain)

        event.send = other_plugin_send
        await self.plugin.record_group_message(event)
        chain = types.SimpleNamespace(chain=[Plain("A delivered reply")])
        await event.send(chain)
        event.fail_send = True
        with self.assertRaises(RuntimeError):
            await event.send(types.SimpleNamespace(chain=[Plain("Must not be saved")]))
        state_scope = PLUGIN.Scope("adapter-a", "999999", "100", (), 999)
        rows = await self.plugin.engine.db("search", state_scope, "", 30)
        self.assertEqual(len(rows), 2)
        self.assertIn("A delivered reply", [r["text"] for r in rows])
        self.assertNotIn("Must not be saved", [r["text"] for r in rows])
        self.assertEqual(len(observed), 2)

    async def test_stream_chunks_not_archived_twice(self):
        event = Event()
        await self.plugin.record_group_message(event)

        async def chunks():
            yield types.SimpleNamespace(chain=[Plain("hello")])
            yield types.SimpleNamespace(chain=[Plain(" world")])

        await event.send_streaming(chunks())
        state_scope = PLUGIN.Scope("adapter-a", "999999", "100", (), 999)
        rows = await self.plugin.engine.db("search", state_scope, "", 30)
        self.assertEqual(len(rows), 3)  # Incoming + two actual sends, no aggregate duplicate.

    async def test_cross_group_tools_known_user_and_hidden_group(self):
        self.config["cross_group"] = {"enabled": True, "scope": "指定群聊", "shared_group_ids": ["100", "200"]}
        await self.plugin.record_group_message(Event("I like Stardew", "other", "200", "222222"))
        await self.plugin.record_group_message(Event("Hidden", "blocked", "300", "222222"))
        event = Event("What do you remember?", "current")
        req = request()
        await self.plugin.assemble_context(event, req)
        result = await self.plugin.get_user_memory(event, "222222", "")
        self.assertNotIn("I like Stardew", result)
        self.assertNotIn("I like Stardew", "".join(p.text for p in req.extra_user_content_parts))
        result = await self.plugin.get_user_memory(event, "222222", "", search_scope="shared")
        self.assertIn("I like Stardew", result)
        self.assertNotIn("Hidden", result)
        focused = await self.plugin.search_memory(event, "Stardew", search_scope="group", group_id="200")
        self.assertIn("I like Stardew", focused)
        expanded = await self.plugin.read_conversation(event, 1, search_scope="group", group_id="200")
        self.assertIn("I like Stardew", expanded)
        self.assertEqual(parse_result(await self.plugin.read_conversation(event, 2))["messages"], [])
        self.assertEqual(parse_result(await self.plugin.get_user_memory(event, "333333"))["messages"], [])

    async def test_known_id_from_earlier_context_works_without_current_mention(self):
        self.config["retrieval"] = {"automatic_enabled": False}
        self.config["context"] = {"recent_message_limit": 1}
        await self.plugin.record_group_message(Event("orchard plan", "old", user="222222"))
        await self.plugin.record_group_message(Event("current topic", "new"))
        event = Event("Recall the plan", "trigger")
        req = request([{"role": "user", "content": "Earlier plugin result: QQ ID 222222"}])
        await self.plugin.assemble_context(event, req)
        result = await self.plugin.get_user_memory(event, "222222", "orchard")
        self.assertIn("orchard plan", result)
        self.assertIn("已知 QQ 号", self.plugin.get_user_memory.__doc__)
        self.assertIn("已知 QQ 号", self.plugin.search_memory.__doc__)

    async def test_disabled_cross_parameters_cannot_read_foreign_memory(self):
        await self.plugin.record_group_message(Event("Foreign evidence", "other", "200"))
        event = Event("Recall evidence")
        await self.plugin.assemble_context(event, request())
        result = await self.plugin.search_memory(event, "evidence", search_scope="shared")
        self.assertIn("未开启跨群", result)
        result = await self.plugin.read_conversation(event, 1, search_scope="group", group_id="200")
        self.assertIn("未开启跨群", result)


    async def test_provider_token_window_is_left_to_core(self):
        self.provider.provider_config["max_context_tokens"] = 1024
        event = Event()
        req = request([{"role": "user", "content": "Old history"}])
        await self.plugin.assemble_context(event, req)
        self.assertEqual(req.contexts, [{"role": "user", "content": "Old history"}])
        self.assertEqual(req.extra_user_content_parts, [])

    async def test_storage_failure_does_not_restore_unbounded_history(self):
        event = Event()
        req = request([{"role": "user", "content": "x" * 50000}])
        with patch.object(self.plugin, "_record_event", side_effect=RuntimeError("disk")):
            await self.plugin.assemble_context(event, req)
        self.assertIn("中间已省略", req.contexts[-1]["content"])
        self.assertLessEqual(sum(PLUGIN.cost(m) for m in req.contexts), 16000)
        self.assertEqual([t.name for t in req.func_tool.tools], ["unrelated_tool"])

    async def test_snapshot_failure_preserves_original_native_history(self):
        event = Event()
        original = [{"role": "user", "content": "legacy" * 10000}]
        req = request(original)
        with patch.object(self.plugin.engine, "db", side_effect=RuntimeError("disk")):
            await self.plugin.assemble_context(event, req)
        self.assertEqual(req.contexts, original)
        self.assertEqual([t.name for t in req.func_tool.tools], ["unrelated_tool"])

    async def test_native_history_snapshot_precedes_trimming(self):
        event = Event()
        original = [{"role": "user", "content": "legacy" * 10000}]
        req = request(original)
        await self.plugin.assemble_context(event, req)
        self.assertIn("中间已省略", req.contexts[-1]["content"])
        self.assertLessEqual(sum(PLUGIN.cost(m) for m in req.contexts), 16000)
        with self.plugin.engine.store.connect() as db:
            row = db.execute("SELECT history FROM native_snapshots").fetchone()
            self.assertIn("legacy", row[0])

    def test_embedding_identity_and_wrong_provider(self):
        cfg = PLUGIN.parse_settings({"semantic_search": {"enabled": True, "provider_id": "embed"}})
        key, provider, dimension = self.plugin._embedding(cfg)
        self.assertEqual(dimension, 2)
        with patch.object(FakeEmbeddingProvider, "provider_config", {
            **FakeEmbeddingProvider.provider_config, "embedding_model": "different"
        }):
            self.assertNotEqual(key, self.plugin._embedding(cfg)[0])
        wrong = PLUGIN.parse_settings({"semantic_search": {"enabled": True, "provider_id": "chat"}})
        with self.assertRaises(ValueError):
            self.plugin._embedding(wrong)

    def test_tool_registration_matches_methods(self):
        for method in ("search_memory", "read_conversation", "get_user_memory"):
            registration = getattr(self.plugin, method).offline_registration
            self.assertEqual(registration[0], "llm_tool")
            self.assertIn(registration[2]["name"], PLUGIN.TOOLS)


if __name__ == "__main__":
    unittest.main()
