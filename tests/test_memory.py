"""Offline tests. No AstrBot, QQ connection, model service, or packages required."""

from result_helpers import parse_result

import asyncio
import copy
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memory.config import ConfigError, RANGES, parse_settings
from memory.engine import Engine
from memory.store import Scope, Store, normalized
from memory.text import MARKER, clean_history, cost, date_bound, pack, terms, trim_history


def message(text="今天玩星露谷", group="100", user="111111", source="1", **extra):
    record = {
        "platform": "adapter-a", "bot": "999999", "group_id": group,
        "source_id": source, "user_id": user, "name": "Test User",
        "role": "user", "ts": time.time(), "text": text, "reply_to": "",
    }
    record.update(extra)
    return record


def scope(shared=(), cutoff=999, **kwargs):
    return Scope("adapter-a", "999999", "100", shared, cutoff, **kwargs)


class ConfigurationTests(unittest.TestCase):
    def test_defaults_and_optional_independence(self):
        cfg = parse_settings({})
        self.assertFalse(cfg.get("semantic_search", "enabled"))
        self.assertFalse(cfg.get("cross_group", "enabled"))
        self.assertTrue(cfg.group_enabled("100"))
        self.assertEqual(cfg.shared_groups("100"), ())
        cfg = parse_settings({"cross_group": {"enabled": True, "scope": "指定群聊", "shared_group_ids": ["100", "200"]}})
        self.assertEqual(cfg.shared_groups("100"), ("100", "200"))
        self.assertFalse(cfg.get("semantic_search", "enabled"))

    def test_invalid_inputs_fail_closed(self):
        for bad in [
            {"context": {"max_tokens": True}},
            {"retrieval": {"response_max_characters": 1999}},
            {"basic": {"group_ids": ["100 OR 1=1"]}},
            {"basic": {"group_ids": [False]}},
            {"cross_group": {"scope": "unknown"}},
            {"basic": {"llm_language": "invalid"}},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_settings(bad)

    def test_groups_intersect_and_normalize(self):
        cfg = parse_settings({
            "basic": {"group_ids": [" 100 ", 200, "100"]},
            "cross_group": {"enabled": True, "scope": "指定群聊", "shared_group_ids": ["100", "200", "300"]},
        })
        self.assertEqual(cfg.get("basic", "group_ids"), ["100", "200"])
        self.assertEqual(cfg.shared_groups("100"), ("100", "200"))
        self.assertEqual(cfg.shared_groups("300"), ())
        cfg = parse_settings({"cross_group": {"enabled": True, "scope": "全部已启用群聊"}})
        self.assertIsNone(cfg.shared_groups("100"))

    def test_unused_semantic_fields_do_not_block(self):
        cfg = parse_settings({"semantic_search": {"enabled": False, "timeout_seconds": -1, "provider_id": 12}})
        self.assertEqual(cfg.get("semantic_search", "provider_id"), "")
        with self.assertRaises(ConfigError):
            parse_settings({"semantic_search": {"enabled": True, "timeout_seconds": -1}})

    def test_v1_defaults_and_cross_group_opt_in(self):
        cfg = parse_settings({})
        for group, key, value in [
            ("context", "max_tokens", 16000),
            ("context", "recent_message_limit", 120),
            ("retrieval", "message_max_characters", 4000),
            ("retrieval", "result_limit", 30),
            ("retrieval", "response_max_characters", 30000),
            ("cross_group", "scope", "全部已启用群聊"),
        ]:
            self.assertEqual(cfg.get(group, key), value)
        self.assertFalse(cfg.get("cross_group", "enabled"))
        self.assertEqual(cfg.shared_groups("100"), ())
        enabled = parse_settings({"cross_group": {"enabled": True}})
        self.assertIsNone(enabled.shared_groups("100"))
        restricted = parse_settings({
            "basic": {"group_ids": ["100", "200"]},
            "cross_group": {"enabled": True},
        })
        self.assertEqual(restricted.shared_groups("100"), ("100", "200"))
        self.assertEqual(restricted.shared_groups("300"), ())
        semantic = parse_settings({"semantic_search": {"enabled": True}})
        self.assertEqual(semantic.get("semantic_search", "timeout_seconds"), 20)

    def test_v1_caps_and_one_above_each_cap(self):
        for (group, key), (_, maximum) in RANGES.items():
            raw = {"context": {"max_tokens": 256000}, "semantic_search": {"enabled": True}}
            raw.setdefault(group, {})[key] = maximum
            with self.subTest(group=group, key=key):
                self.assertEqual(parse_settings(raw).get(group, key), maximum)
                raw[group][key] = maximum + 1
                with self.assertRaises(ConfigError):
                    parse_settings(raw)

    def test_upgrade_preserves_explicit_old_values(self):
        raw = {
            "context": {"max_tokens": 8000, "recent_message_limit": 60, "retrieved_max_tokens": 2000},
            "retrieval": {"result_limit": 8, "tool_call_limit": 3},
            "cross_group": {"enabled": False, "scope": "指定群聊", "shared_group_ids": ["100", "200"]},
        }
        cfg = parse_settings(raw)
        for group, fields in raw.items():
            for key, value in fields.items():
                if key in cfg.values[group]:
                    self.assertEqual(cfg.get(group, key), value)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "archive.sqlite3"
        self.store = Store(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_restart_and_duplicate_events(self):
        mid = self.store.add(message())
        self.assertEqual(mid, self.store.add(message()))
        restarted = Store(self.path)
        self.assertEqual(len(restarted.search(scope(), "星露谷", 8)), 1)
        self.assertEqual(restarted.search(scope(), "星露谷", 8)[0]["text"], "今天玩星露谷")

    def test_chinese_and_exact_search(self):
        self.store.add(message("游戏：星露谷，邀请码 ABC_901", source="1"))
        self.store.add(message("今天下雨", source="2"))
        self.assertEqual(len(self.store.search(scope(), "星露谷", 8)), 1)
        self.assertEqual(len(self.store.search(scope(), "abc_901", 8)), 1)
        self.assertIn("露谷", terms("星露谷"))
        self.assertEqual(self.store.search(scope(), "'; DROP TABLE messages;--", 8), [])

    def test_cross_group_user_instance_and_bot_boundaries(self):
        own = self.store.add(message(source="own"))
        other = self.store.add(message(group="200", source="other"))
        other_user = self.store.add(message(group="200", user="222222", source="other-user"))
        self.store.add(message(group="300", source="not-shared"))
        self.store.add(message(group="200", platform="adapter-b", source="other-adapter"))
        self.store.add(message(group="200", bot="888888", source="other-bot"))
        self.assertEqual({r["id"] for r in self.store.search(scope(), "", 30)}, {own})
        shared = scope(shared=("100", "200"))
        self.assertEqual({r["id"] for r in self.store.search(shared, "", 30)}, {own, other, other_user})
        self.assertEqual({r["id"] for r in self.store.search(shared, "", 30, user="222222")}, {other_user})
        self.assertEqual(self.store.around(scope(), other), [])
        self.assertEqual({r["id"] for r in self.store.search(scope(shared=None), "", 30)}, {own, other, other_user, 4})

    def test_conversation_expansion_and_snapshot(self):
        before = self.store.add(message(group="200", user="222222", source="before"))
        anchor = self.store.add(message(group="200", source="anchor"))
        after = self.store.add(message(group="200", user="222222", source="after"))
        self.store.add(message(group="200", source="future"))
        allowed = scope(shared=("100", "200"), cutoff=after)
        self.assertEqual([r["id"] for r in self.store.around(allowed, anchor)], [before, anchor, after])
        self.assertEqual([r["id"] for r in self.store.around(allowed, before)], [before, anchor, after])

    def test_dates_retention_and_cascading_indexes(self):
        old = self.store.add(message(source="old", ts=100))
        new = self.store.add(message(source="new", ts=200))
        self.store.put_vector(old, "model", [1.0, 0.0])
        self.assertEqual([r["id"] for r in self.store.search(scope(), "", 8, start=150, end=250)], [new])
        self.assertEqual([r["id"] for r in self.store.search(scope(since=150), "", 8)], [new])
        self.assertEqual(self.store.purge(150), 1)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM vectors").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM words WHERE message_id=?", [old]).fetchone()[0], 0)
        self.store.put_vector(old, "model", [1.0, 0.0])  # Deleted during embedding: no resurrection.

    def test_semantic_scope_model_isolation_and_index_opt_in(self):
        old = self.store.add(message(source="old"))
        current = self.store.add(message(source="new"), "model-a")
        blocked = self.store.add(message(group="300", source="blocked"), "model-a")
        self.assertEqual([r["id"] for r in self.store.pending("model-a", ["100"], False)], [current])
        self.assertEqual([r["id"] for r in self.store.pending("model-a", ["100"], True)], [old, current])
        for mid in (old, current, blocked):
            self.store.put_vector(mid, "model-a", [1.0, 0.0])
        self.assertEqual({r["id"] for r in self.store.semantic(scope(), "model-a", [1.0, 0.0], 8)}, {old, current})
        self.assertEqual(self.store.semantic(scope(), "model-b", [1.0, 0.0], 8), [])
        self.assertEqual(self.store.pending("model-b", ["100"], False), [])

    def test_future_database_version_rejected(self):
        with self.store.connect() as db:
            db.execute("PRAGMA user_version=999")
        with self.assertRaises(RuntimeError):
            Store(self.path)

    def test_native_snapshot_is_once_only_not_searchable_and_retained_by_capture_time(self):
        self.store.snapshot("adapter-a", "999999", "100", "conversation", [{"role": "user", "content": "legacy-secret"}], 100)
        self.store.snapshot("adapter-a", "999999", "100", "conversation", [{"role": "user", "content": "trimmed"}], 200)
        self.assertEqual(self.store.search(scope(), "legacy-secret", 8), [])
        with self.store.connect() as db:
            rows = db.execute("SELECT * FROM native_snapshots").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertIn("legacy-secret", rows[0]["history"])
        self.store.purge(150)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM native_snapshots").fetchone()[0], 0)


class ContextTests(unittest.TestCase):
    def test_complete_tool_exchanges_and_input_unchanged(self):
        history = [
            {"role": "user", "content": "old" * 1000},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "a", "function": {"name": "weather"}},
                {"id": "b", "function": {"name": "clock"}},
            ]},
            {"role": "tool", "tool_call_id": "a", "content": "sunny"},
            {"role": "tool", "tool_call_id": "b", "content": "now"},
            {"role": "assistant", "content": "hello"},
        ]
        before = copy.deepcopy(history)
        kept, used = trim_history(history, 500)
        self.assertEqual(len(kept), 4)
        self.assertLessEqual(used, 500)
        self.assertEqual(history, before)
        broken = copy.deepcopy(history)
        del broken[3]
        kept, _ = trim_history(broken, 500)
        self.assertFalse(any(m.get("role") == "tool" or m.get("tool_calls") for m in kept))

    def test_remove_previous_injections_and_memory_tool_results(self):
        history = [
            {"role": "user", "content": [
                {"type": "text", "text": "current question"},
                {"type": "text", "text": MARKER + " old cross-group data"},
            ]},
            {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "cm_search_memory"}}]},
            {"role": "tool", "tool_call_id": "a", "content": "old cross-group secret"},
        ]
        output = clean_history(history)
        self.assertEqual(output, [{"role": "user", "content": [{"type": "text", "text": "current question"}]}])

    def test_json_budget_and_utf8(self):
        row = dict(message("长消息" * 3000), id=1)
        output, ids = pack([row], 700)
        self.assertLessEqual(cost(output), 700)
        self.assertEqual(ids, [1])
        self.assertEqual(len(parse_result(output)["messages"]), 1)
        output, ids = pack([row], 700, {1})
        self.assertEqual(ids, [])

    def test_date_and_vector_validation(self):
        self.assertEqual(date_bound("2026-09-01", True) - date_bound("2026-09-01"), 86400)
        self.assertEqual(date_bound("2026-09-01T08:00:00+08:00"), date_bound("2026-09-01T00:00:00Z"))
        for vector, dimension in [([0, 0], 2), ([1], 2), ([float("nan"), 1], 2)]:
            with self.assertRaises(ValueError):
                normalized(vector, dimension)
        self.assertEqual(normalized([3, 4], 2), [0.6, 0.8])


class FakeEmbedding:
    def __init__(self):
        self.calls = []
        self.fail = False
        self.wait = None

    async def get_embedding(self, text):
        self.calls.append(text)
        if self.wait:
            await self.wait.wait()
        if self.fail:
            raise RuntimeError("API failure with sensitive content")
        return [1.0, 0.0]


class EngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.raw = {}
        self.provider = FakeEmbedding()
        self.warns = []
        self.resolved = 0

        def descriptor(cfg):
            self.resolved += 1
            return "model-a", self.provider, 2

        self.engine = Engine(
            Path(self.temp.name) / "memory.sqlite3",
            lambda: parse_settings(self.raw), descriptor,
            lambda key, msg: self.warns.append((key, msg)),
        )

    async def asyncTearDown(self):
        await self.engine.close()
        self.temp.cleanup()

    def semantic(self):
        self.raw["semantic_search"] = {"enabled": True, "provider_id": "embedding"}
        return self.engine.current()

    async def test_disabled_semantic_makes_zero_provider_calls(self):
        await self.engine.record(message())
        cfg = self.engine.current()
        result = await self.engine.search(cfg, scope(), "星露谷")
        self.assertEqual(len(result), 1)
        self.assertEqual(self.resolved, 0)
        self.assertEqual(self.provider.calls, [])

    async def test_semantic_failure_keeps_keyword_results(self):
        cfg = self.semantic()
        self.provider.fail = True
        await self.engine.record(message())
        result = await self.engine.search(cfg, scope(), "星露谷")
        self.assertEqual(len(result), 1)
        self.assertIn("embedding_search", [w[0] for w in self.warns])
        self.assertNotIn("sensitive", str(self.warns))

    async def test_non_exact_semantic_match(self):
        cfg = self.semantic()
        await self.engine.record(message("我喜欢种田经营游戏"))
        await self.engine._index(cfg, self.engine.descriptor(cfg))
        result = await self.engine.search(cfg, scope(), "farming simulator")
        self.assertEqual(result[0]["text"], "我喜欢种田经营游戏")

    async def test_new_only_indexing_and_backfill(self):
        old = await self.engine.record(message(source="old"))
        cfg = self.semantic()
        new = await self.engine.record(message(source="new"))
        await self.engine._index(cfg, self.engine.descriptor(cfg))
        matches = await self.engine.db("semantic", scope(), "model-a", [1.0, 0.0], 8)
        self.assertEqual([r["id"] for r in matches], [new])
        self.raw["semantic_search"]["index_existing_history"] = True
        cfg = self.engine.current()
        await self.engine._index(cfg, self.engine.descriptor(cfg))
        matches = await self.engine.db("semantic", scope(), "model-a", [1.0, 0.0], 8)
        self.assertEqual({r["id"] for r in matches}, {old, new})

    async def test_config_change_cancels_remote_and_discards_results(self):
        cfg = self.semantic()
        await self.engine.record(message())
        self.provider.wait = asyncio.Event()
        task = asyncio.create_task(self.engine.search(cfg, scope(), "星露谷"))
        for _ in range(100):
            if self.provider.calls:
                break
            await asyncio.sleep(0.001)
        self.raw["semantic_search"]["enabled"] = False
        self.engine.current()
        self.assertEqual(await task, [])
        self.assertFalse(self.engine.remote_tasks)

    async def test_concurrent_recording_is_idempotent(self):
        results = await asyncio.gather(*(self.engine.record(message()) for _ in range(20)))
        self.assertEqual(len(set(results)), 1)


    async def test_all_context_budgets_even_large_unicode_messages(self):
        for i in range(30):
            await self.engine.record(message("长消息" * 500, source=str(i)))
        cfg = self.engine.current()
        for budget in [0, 64, 500, 1000, 8000]:
            native, block, state = await self.engine.prepare(cfg, scope(), [], "长消息", budget)
            total = sum(cost(m) for m in native)
            self.assertLessEqual(total, budget)

    async def test_master_off_stops_recording(self):
        self.raw["basic"] = {"enabled": False}
        self.assertIsNone(await self.engine.record(message()))
        self.assertIsNone(self.engine.store)

    async def test_search_can_reach_evidence_deep_in_long_message(self):
        mid = await self.engine.record(message("background " * 1500 + "secret-code-ALPHA", source="long"))
        cfg = self.engine.current()
        found = await self.engine.search(cfg, scope(), "ALPHA")
        output, _ = pack(found, 1200)
        self.assertIn("secret-code-ALPHA", output)
        self.raw["retrieval"] = {"automatic_enabled": False}
        cfg = self.engine.current()
        _, _, state = await self.engine.prepare(cfg, scope(), [], "", 8000)
        expanded = await self.engine.recall(state, "around", mid=mid, offset=16450)
        self.assertIn("secret-code-ALPHA", expanded)


    async def test_v1_search_can_return_one_hundred_candidates(self):
        self.raw = {"retrieval": {"result_limit": 100}}
        for i in range(110):
            await self.engine.record(message("searchable archive", source=str(i)))
        results = await self.engine.search(self.engine.current(), scope(), "searchable")
        self.assertEqual(len(results), 100)



if __name__ == "__main__":
    unittest.main()
