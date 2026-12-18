"""Native history window tests. Run from the parent of the plugin directory."""

import copy
import unittest

from astrbot_plugin_context_manager.memory.config import (
    SCHEMA,
    ConfigError,
    history_upgrade,
    parse_settings,
)
from astrbot_plugin_context_manager.memory.text import MARKER, cost, trim_history


def message(role, text):
    return {"role": role, "content": text}


def turn(label, size=220):
    return [message("user", label + "?"), message("assistant", label + "x" * size)]


def tool_pair():
    call = {
        "role": "assistant",
        "tool_calls": [
            {"id": key, "function": {"name": "search", "arguments": "{}"}}
            for key in ("t1", "t2")
        ],
    }
    results = [
        {"role": "tool", "tool_call_id": key, "content": "read " + key}
        for key in ("t2", "t1")
    ]
    return [call, *results]


class WindowTests(unittest.TestCase):
    def window(self, history, limit, percent=25, lang="en"):
        before = copy.deepcopy(history)
        kept, size = trim_history(history, limit, lang, percent)
        self.assertEqual(history, before)
        self.assertEqual(size, sum(map(cost, kept)))
        self.assertLessEqual(size, limit)
        self.assertEqual(trim_history(kept, limit, lang, percent), (kept, size))
        return kept

    def test_existing_installation_and_webui(self):
        key = "trim_reserve_percent"
        old = parse_settings({"context": {"max_tokens": 8000}})
        self.assertFalse(old.get("native_history", "enabled"))
        self.assertEqual(old.get("native_history", "max_tokens"), 8000)
        self.assertEqual(old.get("native_history", key), 25)
        for value in (0, 1, 25, 50):
            cfg = parse_settings({"native_history": {"enabled": True, key: value}})
            self.assertEqual(cfg.get("native_history", key), value)
        for value in (-1, 51, True, 4.5, "20"):
            with self.assertRaises(ConfigError):
                parse_settings({"native_history": {"enabled": True, key: value}})

    def test_upgrade_copies_limits_only_once(self):
        for reserve in (0, 25, 50):
            previous = {
                "context": {
                    "recent_message_limit": 60,
                    "recent_group_enabled": True,
                    "max_tokens": 48000,
                    "trim_reserve_percent": reserve,
                },
                "native_history": {
                    "enabled": False,
                    "max_tokens": 16000,
                    "trim_reserve_percent": 25,
                },
            }
            updated = {**previous, **history_upgrade(previous)}
            self.assertFalse(history_upgrade(updated))
            self.assertEqual(previous["context"]["max_tokens"], 48000)
            self.assertEqual(
                updated["native_history"],
                {
                    "enabled": False,
                    "max_tokens": 48000,
                    "trim_reserve_percent": reserve,
                },
            )
            self.assertEqual(
                parse_settings(previous).signature, parse_settings(updated).signature
            )
            self.assertTrue(updated["context"]["recent_group_enabled"])
            self.assertEqual(updated["context"]["recent_message_limit"], 60)
            updated["native_history"]["max_tokens"] = 16000
            self.assertEqual(
                parse_settings(updated).get("native_history", "max_tokens"), 16000
            )
        self.assertFalse(history_upgrade({}))

    def test_independent_controls(self):
        expected = {
            "context": ["recent_group_enabled", "recent_message_limit"],
            "native_history": ["enabled", "max_tokens", "trim_reserve_percent"],
        }
        for group, keys in expected.items():
            visible = [
                key
                for key, opt in SCHEMA[group]["items"].items()
                if not opt.get("invisible")
            ]
            self.assertEqual(visible, keys)
            self.assertNotIn("condition", SCHEMA[group])
        for native in (False, True):
            for supplement in (False, True):
                cfg = parse_settings(
                    {
                        "context": {"recent_group_enabled": supplement},
                        "native_history": {"enabled": native},
                    }
                )
                self.assertEqual(cfg.get("native_history", "enabled"), native)
                self.assertEqual(cfg.get("context", "recent_group_enabled"), supplement)

    def test_disabled_native_limits_do_not_block_recent_chat(self):
        raw = {
            "native_history": {"max_tokens": 1},
            "context": {"recent_group_enabled": True},
        }
        self.assertTrue(parse_settings(raw).get("context", "recent_group_enabled"))
        raw["native_history"]["enabled"] = True
        with self.assertRaises(ConfigError):
            parse_settings(raw)

    def test_no_early_trim_and_no_mutation(self):
        history = turn("first") + turn("second") + turn("last")
        for extra in (0, 1, 50):
            kept = self.window(history, sum(map(cost, history)) + extra, 50)
            self.assertEqual(kept, history)
            self.assertIsNot(kept[0], history[0])
        self.assertEqual(self.window([], 16000), [])

    def test_rollover_in_batches(self):
        unit = sum(map(cost, turn("01")))
        for reserve, expected in (
            (0, [6, 7, 8, 9, 10]),
            (25, [6, 8, 10]),
            (50, [6, 9]),
        ):
            shifts = []
            history = []
            for i in range(1, 11):
                retained = self.window(history, 4 * unit, reserve)
                if history != retained:
                    shifts.append(i)
                    self.assertEqual(retained, history[-len(retained) :])
                    self.assertEqual(retained[0]["role"], "user")
                history = retained + turn(f"{i:02d}")
            self.assertEqual(shifts, expected)

    def test_equal_distance_keeps_more(self):
        history = turn("a") + turn("b") + turn("c")
        unit = sum(map(cost, turn("a")))
        self.assertEqual(self.window(history, unit * 2), history[-4:])

    def test_last_turn_may_exceed_soft_target(self):
        last = turn("new", 800)
        self.assertEqual(self.window(turn("old") + last, 1000, 50), last)

    def test_complete_tool_exchange_and_checkpoint(self):
        checkpoint = {"role": "_checkpoint", "content": {"id": "previous"}}
        last = [
            message("user", "find"),
            *tool_pair(),
            message("assistant", "found"),
            checkpoint,
        ]
        history = turn("old", 1800) + last
        self.assertEqual(self.window(history, sum(map(cost, last)), 50), last)
        self.assertEqual(
            self.window(history + turn("next", 720), 1000), turn("next", 720)
        )

    def test_oversized_tool_result_is_atomic(self):
        exchange = tool_pair()
        exchange[1]["content"] = "x" * 3200
        final = message("assistant", "answer")
        self.assertEqual(
            self.window([message("user", "go"), *exchange, final], 1000), [final]
        )
        self.assertEqual(self.window(exchange[:2] + [final], 1000), [final])

    def test_long_text_and_utf8(self):
        anchor = {"role": "_checkpoint", "content": {"id": "c1"}}
        text = "开头" + "🤖" * 1300 + "末尾"
        for lang, marker in (("en", "omitted"), ("zh", "省略")):
            kept = self.window([message("assistant", text), anchor], 1000, 50, lang)
            self.assertEqual(kept[-1], anchor)
            shown = kept[0]["content"]
            self.assertTrue(shown.startswith("开头") and shown.endswith("末尾"))
            self.assertIn(marker, shown)
            self.assertNotIn("�", shown)

    def test_old_notes_removed_before_deciding_overflow(self):
        live = turn("one") + turn("two")
        history = live + [message("user", MARKER + "x" * 5000)]
        self.assertEqual(self.window(history, sum(map(cost, live))), live)

    def test_persona_examples_and_latest_user(self):
        examples = [dict(m, _no_save=True) for m in turn("sample", 50)]
        history = examples + turn("early", 700) + turn("now")
        self.assertEqual(self.window(history, 1000), examples + turn("now"))
        last = turn("large", 850)
        self.assertEqual(self.window(examples + last, 1000), last)

    def test_excess_media_stays_whole(self):
        image = {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64," + "a" * 1500},
        }
        history = [message("user", [image]), message("assistant", "description")]
        self.assertEqual(self.window(history, 1000), history[-1:])

    def test_tight_window_uses_legacy_message_cutoff(self):
        history = turn("before", 600) + turn("after", 210)
        self.assertEqual(
            self.window(history, sum(map(cost, history[1:])), 0), history[1:]
        )
