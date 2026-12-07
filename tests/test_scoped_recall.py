"""Scope selection and cumulative budgets, with synthetic archives only."""

from result_helpers import parse_result

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from test_memory import FakeEmbedding, message, scope
from memory.config import ConfigError, parse_settings
from memory.engine import Engine
from memory.store import Store
from memory.text import cost


class ScopeSelectionTests(unittest.TestCase):
    def test_selection_intersects_permissions_without_changing_current_group(self):
        permission = scope(shared=("100", "200"))
        selected = permission.select("group", "200")
        self.assertEqual(selected.group, "100")
        self.assertEqual(selected.selected_group, "200")
        for mode, group in [
            ("all", ""), ("current", "200"), ("shared", "200"),
            ("group", ""), ("group", "200 OR 1=1"), ("group", "300"),
        ]:
            with self.subTest(mode=mode, group=group), self.assertRaises(ValueError):
                permission.select(mode, group)
        for mode, group in [("shared", ""), ("group", "200")]:
            with self.assertRaises(ValueError):
                scope().select(mode, group)
        self.assertEqual(scope().select("group", "100").shared, ())

    def test_keyword_vector_and_expansion_have_same_scope_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "memory.sqlite3")
            local = store.add(message("archive local", source="local"))
            foreign = store.add(message("archive foreign", group="200", source="foreign"))
            neighbor = store.add(message("archive neighbor", group="200", user="222222", source="neighbor"))
            store.add(message("archive blocked", group="300", source="blocked"))
            store.add(message("archive other-bot", group="200", bot="888888", source="bot"))
            store.add(message("archive other-adapter", group="200", platform="adapter-b", source="adapter"))
            future = store.add(message("archive future", group="200", source="future"))
            for mid in range(1, future + 1):
                store.put_vector(mid, "model", [1.0, 0.0])
            permission = scope(shared=("100", "200"), cutoff=future - 1)
            for selected, expected in [
                (permission.select(), {local}),
                (permission.select("shared"), {local, foreign, neighbor}),
                (permission.select("group", "200"), {foreign, neighbor}),
                (permission.select("group", "100"), {local}),
            ]:
                self.assertEqual({r["id"] for r in store.search(selected, "archive", 100)}, expected)
                self.assertEqual({r["id"] for r in store.semantic(selected, "model", [1.0, 0.0], 100)}, expected)
            focused = permission.select("group", "200")
            self.assertEqual(store.around(permission.select(), foreign), [])
            self.assertEqual(store.around(focused, local), [])
            self.assertEqual({r["id"] for r in store.around(focused, neighbor)}, {foreign, neighbor})
            self.assertEqual({r["id"] for r in store.around(focused, foreign)}, {foreign, neighbor})



class ScopedRecallTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.raw = {"cross_group": {"enabled": True}}
        self.provider = FakeEmbedding()
        self.engine = Engine(
            Path(self.temp.name) / "memory.sqlite3", lambda: parse_settings(self.raw),
            lambda cfg: ("test", self.provider, 2), lambda *args: None,
        )

    async def asyncTearDown(self):
        await self.engine.close()
        self.temp.cleanup()

    async def prepare(self, permission=None, local=16000, cross=32000, history=None):
        cfg = self.engine.current()
        return await self.engine.prepare(
            cfg, permission or scope(shared=None), history or [], "archive", local, cross,
        )

    async def test_automatic_and_default_tools_remain_local_with_semantics(self):
        self.raw["context"] = {"recent_group_enabled": True}
        self.raw["semantic_search"] = {"enabled": True, "provider_id": "test"}
        local = await self.engine.record(message("archive local", source="local"))
        foreign = await self.engine.record(message("archive foreign", group="200", source="foreign"))
        await self.engine.db("put_vector", local, "test", [1.0, 0.0])
        await self.engine.db("put_vector", foreign, "test", [1.0, 0.0])
        _, block, state = await self.prepare()
        self.assertIn("archive local", block)
        self.assertNotIn("archive foreign", block)
        default = await self.engine.recall(state, "search", query="archive")
        self.assertNotIn("archive foreign", default)
        broad = await self.engine.recall(state, "search", query="archive", search_scope="shared")
        self.assertIn("archive foreign", broad)

    async def test_shared_then_group_followup_can_revisit_results(self):
        foreign = await self.engine.record(message("archive foreign", group="200", source="foreign"))
        await self.engine.record(message("archive third", group="300", source="third"))
        _, _, state = await self.prepare()
        broad = await self.engine.recall(state, "search", query="archive", search_scope="shared")
        self.assertIn("archive third", broad)
        focused = await self.engine.recall(
            state, "user", user="111111", query="archive", search_scope="group", group_id="200",
        )
        self.assertIn("archive foreign", focused)
        self.assertNotIn("archive third", focused)
        default = await self.engine.recall(state, "around", mid=foreign)
        self.assertEqual(parse_result(default)["messages"], [])
        expanded = await self.engine.recall(state, "around", mid=foreign, search_scope="group", group_id="200")
        self.assertIn("archive foreign", expanded)

    async def test_disabled_cross_group_denies_all_routes(self):
        self.raw["cross_group"]["enabled"] = False
        foreign = await self.engine.record(message("archive foreign", group="200", source="foreign"))
        # Even an overly broad supplied Scope must not bypass the config switch.
        _, block, state = await self.prepare()
        self.assertNotIn("archive foreign", block)
        for action in ("search", "user", "around"):
            for mode, group in (("shared", ""), ("group", "200")):
                response = await self.engine.recall(
                    state, action, query="archive", user="111111", mid=foreign,
                    search_scope=mode, group_id=group,
                )
                self.assertIn("未开启跨群", response)
                self.assertNotIn("archive foreign", response)

    async def test_unauthorized_group_and_malformed_user_are_denied(self):
        _, _, state = await self.prepare(scope(shared=("100", "200")))
        denied = await self.engine.recall(state, "search", search_scope="group", group_id="300")
        self.assertIn("共享范围", denied)
        denied = await self.engine.recall(state, "user", user="unknown-id", search_scope="shared")
        self.assertIn("纯数字", denied)

    async def test_any_known_user_keyword_semantic_and_focused_expansion(self):
        self.raw["semantic_search"] = {"enabled": True, "provider_id": "test"}
        wanted = await self.engine.record(message("orchard evidence", group="200", user="222222", source="wanted"))
        other = await self.engine.record(message("orchard other speaker", group="200", user="333333", source="other"))
        for mid in (wanted, other):
            await self.engine.db("put_vector", mid, "test", [1.0, 0.0])
        cfg = self.engine.current()
        permission = scope(shared=("100", "200"))
        self.assertEqual(
            [r["id"] for r in await self.engine.search(cfg, permission, "different words", user="222222")],
            [wanted],
        )
        _, block, state = await self.prepare(permission)
        result = await self.engine.recall(state, "user", user="222222", query="orchard", search_scope="shared")
        self.assertIn("orchard evidence", result)
        self.assertNotIn("other speaker", result)
        focused = await self.engine.recall(
            state, "search", user="222222", query="different words", search_scope="group", group_id="200", semantic=True,
        )
        self.assertIn("orchard evidence", focused)
        self.assertNotIn("other speaker", focused)
        expanded = await self.engine.recall(state, "around", mid=wanted, search_scope="group", group_id="200")
        self.assertIn("orchard evidence", expanded)
        self.assertIn("other speaker", expanded)

    async def test_user_id_filter_cannot_cross_group_bot_adapter_or_time_boundaries(self):
        permitted = await self.engine.record(message("known user", group="200", user="222222", source="allowed"))
        for changes in [
            {"group": "300"}, {"group": "200", "bot": "other"},
            {"group": "200", "platform": "other"}, {"group": "200", "ts": 1},
        ]:
            await self.engine.record(message("excluded evidence", user="222222", source=str(changes), **changes))
        cutoff = await self.engine.db("add", message("boundary", source="boundary"))
        await self.engine.record(message("future evidence", group="200", user="222222", source="future"))
        self.raw["storage"] = {"retention_days": 1}
        _, _, state = await self.prepare(scope(shared=("100", "200"), cutoff=cutoff))
        result = await self.engine.recall(state, "user", user="222222", search_scope="shared")
        self.assertEqual([r["memory_id"] for r in parse_result(result)["messages"]], [permitted])
        self.raw["cross_group"]["enabled"] = False
        _, _, state = await self.prepare(scope())
        result = await self.engine.recall(state, "user", user="222222")
        self.assertEqual(parse_result(result)["messages"], [])
        self.assertIn("未开启跨群", await self.engine.recall(state, "user", user="222222", search_scope="shared"))

    async def test_numeric_unseen_ids_are_empty_and_invalid_ids_are_not_looked_up(self):
        _, _, state = await self.prepare()
        for ident in ["888888", "777777"]:
            result = await self.engine.recall(state, "user", user=ident, search_scope="shared")
            self.assertEqual(parse_result(result)["messages"], [])
        for ident in ["nickname", "222222 OR 1=1", "１２３４５６", 222222, None]:
            result = await self.engine.recall(state, "user", user=ident, search_scope="shared")
            self.assertIn("纯数字", result)



    async def test_config_change_revokes_prepared_cross_request(self):
        await self.engine.record(message("archive foreign", group="200", source="foreign"))
        _, _, state = await self.prepare()
        self.raw["cross_group"]["enabled"] = False
        result = await self.engine.recall(state, "search", search_scope="shared")
        self.assertIn("设置已更新", result)
        self.assertNotIn("archive foreign", result)


if __name__ == "__main__":
    unittest.main()
