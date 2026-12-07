"""Offline regression coverage for global cards and paged, scoped user history."""

from result_helpers import parse_result

import asyncio
import json
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_memory import message, scope
import test_adapter
from test_adapter import Event, PLUGIN, request
from memory.config import parse_settings
from memory.engine import Engine
from memory.store import Store
from memory.text import cost, clean_history


class StoreV130Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "archive.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def card(self, permission=None, user="111111", now=10000000, **kwargs):
        return self.store.personal_card(permission or scope(), user, now, 14, 90, **kwargs)

    def test_exclusion_before_lexical_semantic_and_recent_limits(self):
        other = self.store.add(message("archive", group="200", source="other", ts=1))
        for i in range(20):
            mid = self.store.add(message("archive archive", source=str(i), ts=10 + i))
            self.store.put_vector(mid, "test", [1., 0.])
        self.store.put_vector(other, "test", [1., 0.])
        selected = scope(shared=None).select("shared", exclude_current_group=True)
        self.assertEqual([r["id"] for r in self.store.search(selected, "archive", 1)], [other])
        self.assertEqual([r["id"] for r in self.store.semantic(selected, "test", [1., 0.], 1)], [other])
        self.assertEqual([r["id"] for r in self.store.recent_user_page(selected, "111111", 1)], [other])
        for mode, group, exclude in [("current", "", True), ("group", "100", True), ("shared", "", "true")]:
            with self.assertRaises(ValueError):
                scope(shared=None).select(mode, group, exclude)
        with self.assertRaises(ValueError):
            scope().select("shared", exclude_current_group=True)

    def test_global_identity_and_revision_prevent_lost_updates(self):
        first = self.card(values={"confirmed": "喜欢简明解释"}, expected_revision=0)
        self.assertEqual(first["revision"], 1)
        other = replace(scope(), group="200")
        self.assertEqual(self.card(other)["sections"], first["sections"])
        stale = self.card(other, values={"confirmed": "bad overwrite"}, expected_revision=0)
        self.assertEqual(stale["status"], "revision_conflict")
        self.assertEqual(self.card()["sections"], first["sections"])
        for isolated in (replace(scope(), bot="888888"), replace(scope(), platform="adapter-b")):
            self.assertEqual(self.card(isolated)["revision"], 0)
        self.assertEqual(self.card(user="222222")["sections"], {})

    def test_drafts_expire_without_refresh_from_other_changes(self):
        now = 10000000
        first = self.card(now=now, values={"confirmed": "A", "tentative": "Only one conversation"}, expected_revision=0)
        changed = self.card(now=now + 13 * 86400, values={"confirmed": "B", "tentative": "Only one conversation"}, expected_revision=first["revision"])
        live = self.card(now=now + 15 * 86400)
        self.assertEqual(live["sections"], {"confirmed": "B"})
        self.assertGreater(live["revision"], changed["revision"])

    def test_noop_read_and_clear_do_not_leave_old_content_or_reset_revision(self):
        first = self.card(values={"confirmed": "A"}, expected_revision=0)
        same = self.card(now=10000000 + 80 * 86400, values={"confirmed": "A"}, expected_revision=first["revision"])
        self.assertEqual(same["status"], "unchanged")
        expired = self.card(now=10000000 + 91 * 86400)
        self.assertEqual(expired["sections"], {})
        self.assertGreater(expired["revision"], first["revision"])
        stale = self.card(values={"confirmed": "A"}, expected_revision=first["revision"])
        self.assertEqual(stale["status"], "revision_conflict")
        fresh = self.card(values={"current_work": "B"}, expected_revision=expired["revision"])
        cleared = self.card(values={}, expected_revision=fresh["revision"])
        self.assertEqual(cleared["sections"], {})
        self.assertGreater(cleared["revision"], fresh["revision"])

    def test_new_tentative_note_does_not_refresh_an_old_note(self):
        first = self.card(values={"tentative": "old note"}, expected_revision=0)
        self.card(now=10000000 + 13 * 86400, values={"tentative": "old note\nnew note"}, expected_revision=first["revision"])
        live = self.card(now=10000000 + 15 * 86400)
        self.assertEqual(live["sections"], {"tentative": "new note"})

    def test_separate_connections_enforce_revision_atomically(self):
        from concurrent.futures import ThreadPoolExecutor
        other = Store(self.store.path)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(store.personal_card, scope(), "111111", 10000000, 14, 90,
                                   values={"confirmed": text}, expected_revision=0)
                       for store, text in [(self.store, "left"), (other, "right")]]
            self.assertEqual(sorted(f.result()["status"] for f in futures), ["ok", "revision_conflict"])

    def test_revoked_queued_card_operations_do_not_write_or_expire(self):
        first = self.card(values={"confirmed": "retain"}, expected_revision=0)
        with self.assertRaisesRegex(ValueError, "settings changed"):
            self.card(values={}, expected_revision=first["revision"], allowed=lambda: False)
        permission_checks = iter([True, False])
        with self.assertRaisesRegex(ValueError, "settings changed"):
            self.card(values={"confirmed": "rollback"}, expected_revision=first["revision"],
                      allowed=lambda: next(permission_checks))
        self.store.purge_cards(10000000 + 100 * 86400, 14, 90, allowed=lambda: False)
        self.assertEqual(self.card()["sections"], {"confirmed": "retain"})

    def test_maintenance_expires_and_schema_two_upgrade_preserves_archive(self):
        mid = self.store.add(message("Existing archive"))
        self.card(values={"tentative": "draft"}, expected_revision=0)
        self.store.purge_cards(10000000 + 15 * 86400, 14, 90)
        self.assertEqual(self.card()["sections"], {})
        with self.store.connect() as db:
            db.execute("DROP TABLE personal_cards")
            db.execute("PRAGMA user_version=2")
        upgraded = Store(self.store.path)
        self.assertEqual(upgraded.search(scope(), "Existing", 10)[0]["id"], mid)
        with upgraded.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)


class EngineV130Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.raw = {"retrieval": {"automatic_enabled": False},
                    "personal_context": {"enabled": True, "updates_enabled": True},
                    "cross_group": {"enabled": True}}
        self.engine = Engine(Path(self.temp.name) / "archive.sqlite3", lambda: parse_settings(self.raw),
                             lambda _: None, lambda *args: None)

    async def asyncTearDown(self):
        await self.engine.close()
        self.temp.cleanup()

    async def prepare(self, permission=None, allowance=16000, current_user="111111"):
        return await self.engine.prepare(self.engine.current(), permission or scope(shared=None), [], "", allowance,
                                         max(allowance, 32000), current_user=current_user)

    async def test_recent_pages_ties_cutoff_exact_user_and_other_group_exclusion(self):
        for i in range(8):
            await self.engine.record(message("recent " + str(i), source=str(i), group="200", ts=100))
        await self.engine.record(message("different user", source="other", user="222222", group="200", ts=101))
        await self.engine.record(message("this group", source="local", ts=102))
        _, _, state = await self.prepare(scope(shared=None, cutoff=10))
        await self.engine.record(message("arrived later", source="late", group="200", ts=200))
        args = dict(user="111111", search_scope="shared", exclude_current_group=True, limit=3)
        first = parse_result(await self.engine.recall(state, "user", **args))
        self.assertEqual([r["memory_id"] for r in first["messages"]], [8, 7, 6])
        self.assertEqual(first["requested_count"], 3)
        self.assertFalse(first["budget_limited"])
        second = parse_result(await self.engine.recall(state, "user", cursor=first["next_cursor"], **args))
        self.assertEqual([r["memory_id"] for r in second["messages"]], [5, 4, 3])
        third = parse_result(await self.engine.recall(state, "user", cursor=second["next_cursor"], **args))
        self.assertEqual([r["memory_id"] for r in third["messages"]], [2, 1])
        self.assertFalse(third["has_more"])
        self.assertIsNone(third["next_cursor"])

    async def test_cursor_cannot_change_scope_or_reply(self):
        for i in range(3):
            await self.engine.record(message(source=str(i)))
        _, _, state = await self.prepare()
        first = parse_result(await self.engine.recall(state, "user", user="111111", limit=1))
        cursor = first["next_cursor"]
        bad = await self.engine.recall(state, "user", user="111111", limit=1, cursor=cursor, search_scope="shared")
        self.assertIn("翻页标记暂不可用", bad)
        _, _, new_state = await self.prepare()
        self.assertIn("翻页标记暂不可用", await self.engine.recall(new_state, "user", user="111111", cursor=cursor))

    async def test_recent_cap_budget_and_empty_query_never_embeds(self):
        self.raw["retrieval"]["recent_user_limit"] = 2
        for i in range(6):
            await self.engine.record(message("消息" * 1000, source=str(i)))
        _, _, state = await self.prepare()
        with patch.object(self.engine, "search", side_effect=AssertionError("No ranked search")):
            first = parse_result(await self.engine.recall(state, "user", user="111111", limit=50))
        self.assertEqual(first["effective_limit"], 2)
        self.assertEqual(first["returned_count"], 2)
        self.assertTrue(first["has_more"])
        self.raw["retrieval"]["response_max_characters"] = 2000
        _, _, state = await self.prepare()
        output = await self.engine.recall(state, "user", user="111111", limit=50)
        payload = parse_result(output)
        self.assertTrue(payload["budget_limited"])
        self.assertEqual(payload["returned_count"], 1)
        self.assertLessEqual(len(output), 2000)

    async def test_global_card_works_with_cross_search_disabled(self):
        self.raw["cross_group"]["enabled"] = False
        _, block, state = await self.prepare(scope())
        created = parse_result(await self.engine.personal(state, "111111", update=True, confirmed="喜欢中文", current_work="Working on a plugin"))
        self.assertEqual(created["revision"], 1)
        other = replace(scope(), group="200")
        _, _, other_state = await self.prepare(other)
        read = parse_result(await self.engine.personal(other_state, "111111"))
        self.assertIn("喜欢中文", read["personal_context"]["content"])
        self.assertIn("未开启跨群", await self.engine.recall(other_state, "user", user="111111", search_scope="shared"))
        cleared = parse_result(await self.engine.personal(other_state, "111111", update=True, expected_revision=1, clear=True))
        self.assertEqual(cleared["characters"], 0)
        _, _, fresh = await self.prepare()
        self.assertEqual(parse_result(await self.engine.personal(fresh, "111111"))["personal_context"]["content"], "")

    async def test_unicode_cap_and_corrected_write_after_failure(self):
        _, _, state = await self.prepare()
        result = parse_result(await self.engine.personal(state, "111111", update=True, confirmed="中" * 1000))
        self.assertEqual(result["characters"], 1000)
        over = await self.engine.personal(state, "111111", update=True, expected_revision=1, confirmed="中" * 1000 + " ")
        self.assertIn("1001 字符", over)
        third = await self.engine.personal(state, "111111", update=True, expected_revision=1, clear=True)
        self.assertEqual(parse_result(third)["status"], "ok")

    async def test_concurrent_replies_cannot_overwrite_same_revision(self):
        _, _, left = await self.prepare()
        _, _, right = await self.prepare(replace(scope(), group="200"))
        responses = await asyncio.gather(
            self.engine.personal(left, "111111", update=True, confirmed="Left"),
            self.engine.personal(right, "111111", update=True, confirmed="Right"))
        self.assertEqual(sorted(parse_result(r)["status"] for r in responses), ["ok", "revision_conflict"])

    async def test_feature_off_retains_card_and_settings_change_revokes_access(self):
        _, _, state = await self.prepare()
        await self.engine.personal(state, "111111", update=True, confirmed="Remember me")
        self.raw["personal_context"]["enabled"] = False
        self.assertNotIn("Remember me", await self.engine.personal(state, "111111"))
        _, block, off = await self.prepare()
        self.assertNotIn("Remember me", block)
        self.assertIn("未开启", await self.engine.personal(off, "111111"))
        self.raw["personal_context"]["enabled"] = True
        _, _, fresh = await self.prepare()
        self.assertIn("Remember me", await self.engine.personal(fresh, "111111"))

    async def test_large_card_autoload_only_speaker_independent_of_native_window(self):
        self.raw["personal_context"].update(max_characters=5000, automatic_enabled=True)
        _, _, state = await self.prepare()
        await self.engine.personal(state, "111111", update=True, confirmed="中文" * 2400)
        native, block, fresh = await self.prepare()
        self.assertIn("当前成员的个人卡片", block)
        self.assertIn('"omitted":false', block)
        self.assertLessEqual(cost(block) + sum(cost(m) for m in native), 16000)
        _, other_block, _ = await self.prepare(current_user="222222")
        self.assertNotIn("中文", other_block)
        for budget in (0, 100, 1000, 4000, 8000):
            native, block, fresh = await self.prepare(allowance=budget)
            self.assertLessEqual(sum(cost(m) for m in native), budget)
            self.assertIn("中文" * 2400, block)

    async def test_full_card_read_and_noop_revision(self):
        self.raw["personal_context"]["max_characters"] = 5000
        self.raw["context"] = {"max_tokens": 64000, "retrieved_max_tokens": 32000}
        _, _, state = await self.prepare(allowance=64000)
        await self.engine.personal(state, "111111", update=True, confirmed="中" * 4000)
        state.local_limit = 2000
        parts, offset = [], 0
        while offset is not None:
            output = parse_result(await self.engine.personal(state, "111111", offset=offset))
            card = output["personal_context"]
            parts.append(card["content"])
            offset = card["next_offset"]
        self.assertEqual("".join(parts), "confirmed:\n" + "中" * 4000)
        _, _, fresh = await self.prepare(allowance=64000)
        no_op = parse_result(await self.engine.personal(fresh, "111111", update=True, expected_revision=1, confirmed="中" * 4000))
        self.assertEqual(no_op["status"], "unchanged")
        self.assertEqual(no_op["revision"], 1)

    async def test_defaults_tool_only_read_write_disabled_and_old_output_cleaned(self):
        cfg = parse_settings({})
        self.assertFalse(cfg.get("personal_context", "enabled"))
        self.assertEqual(cfg.get("personal_context", "max_characters"), 1000)
        self.raw["personal_context"]["updates_enabled"] = False
        self.raw["retrieval"]["tools_enabled"] = False
        _, block, state = await self.prepare()
        self.assertIn("暂未开启更新", await self.engine.personal(state, "111111", update=True, confirmed="A"))
        self.assertIn('"revision":0', await self.engine.personal(state, "111111"))
        self.assertEqual(clean_history([
            {"role": "assistant", "tool_calls": [{"id": "1", "function": {"name": "cm_get_personal_context"}}]},
            {"role": "tool", "tool_call_id": "1", "content": "old card"}]), [])


class AdapterV130Tests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    asyncTearDown = test_adapter.AdapterTests.asyncTearDown

    async def test_independent_personal_tool_visibility_and_event_authorization(self):
        self.config["retrieval"] = {"tools_enabled": False}
        self.config["personal_context"] = {"enabled": True}
        event, req = Event(), request()
        await self.plugin.assemble_context(event, req)
        self.assertEqual({t.name for t in req.func_tool.tools}, {"cm_get_personal_context", "unrelated_tool"})
        self.config["personal_context"]["updates_enabled"] = True
        event, req = Event(source="second"), request()
        await self.plugin.assemble_context(event, req)
        self.assertEqual({t.name for t in req.func_tool.tools}, {"cm_get_personal_context", "cm_update_personal_context", "unrelated_tool"})
        result = await self.plugin.update_personal_context(event, "111111", 0, confirmed="Remember me")
        self.assertEqual(parse_result(result)["status"], "ok")
        other, req = Event(group="200", source="third"), request()
        await self.plugin.assemble_context(other, req)
        self.assertIn("Remember me", await self.plugin.get_personal_context(other, "111111"))
        other.private = True
        self.assertIn("未开启", await self.plugin.get_personal_context(other, "111111"))

    async def test_automatic_card_current_speaker_on_real_hook(self):
        self.config["personal_context"] = {"enabled": True, "updates_enabled": True, "automatic_enabled": True}
        event = Event(source="first")
        await self.plugin.assemble_context(event, request())
        await self.plugin.update_personal_context(event, "111111", 0, confirmed="continuity across groups")
        other, req = Event(source="second", group="200"), request()
        await self.plugin.assemble_context(other, req)
        self.assertIn("continuity across groups", "".join(p.text for p in req.extra_user_content_parts))
        other, req = Event(source="third", group="200", user="222222"), request()
        await self.plugin.assemble_context(other, req)
        self.assertNotIn("continuity across groups", "".join(p.text for p in req.extra_user_content_parts))
