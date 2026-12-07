"""Local-time preservation, automatic upgrades and pre-call budget planning."""

from result_helpers import parse_result

import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from unittest.mock import patch

import test_adapter as adapter
from test_memory import message, scope
from memory.config import parse_settings
from memory.engine import Engine
from memory.store import Store
from memory.text import cost, date_bound, local_time, public_message


class LocalTimeTests(unittest.TestCase):
    def test_new_records_keep_offset_and_old_rows_remain_utc(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("""
                    CREATE TABLE messages(
                        id INTEGER PRIMARY KEY, platform TEXT NOT NULL, bot TEXT NOT NULL,
                        group_id TEXT NOT NULL, source_id TEXT NOT NULL, user_id TEXT NOT NULL,
                        name TEXT NOT NULL, role TEXT NOT NULL, ts REAL NOT NULL,
                        text TEXT NOT NULL, reply_to TEXT NOT NULL DEFAULT '',
                        eligible_key TEXT NOT NULL DEFAULT '',
                        UNIQUE(platform,bot,group_id,source_id)
                    );
                    PRAGMA user_version=1;
                """)
                db.execute(
                    "INSERT INTO messages VALUES(1,?,?,?,?,?,?,?,?,?,?,?)",
                    ("adapter-a", "999999", "100", "old", "111111", "Old", "user", 100.0, "old text", "", ""),
                )
            store = Store(path)
            old = store.search(scope(), "", 10)[0]
            self.assertEqual(old["local_time"], "")
            self.assertEqual(old["ts"], 100.0)
            self.assertEqual(public_message(old)["time_utc"], "1970-01-01T00:01:40+00:00")
            record = message(source="new", ts=200)
            with patch("memory.store.local_time", return_value="1970-01-01T08:03:20+08:00"):
                new_id = store.add(record)
            with patch("memory.store.local_time", return_value="1970-01-01T03:03:20+03:00"):
                self.assertEqual(Store(path).add(record), new_id)
            row = next(r for r in Store(path).search(scope(), "", 10) if r["id"] == new_id)
            self.assertEqual(public_message(row)["time_local"], "1970-01-01T08:03:20+08:00")
            self.assertNotIn("time_utc", public_message(row))
            self.assertEqual(row["ts"], 200)
            with store.connect() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)

    def test_actual_host_local_format_and_naive_date_filters_agree(self):
        expected = datetime(2026, 9, 29, 12, 30).timestamp()
        self.assertEqual(date_bound("2026-09-29T12:30:00"), expected)
        formatted = local_time(expected)
        self.assertIsNotNone(datetime.fromisoformat(formatted).utcoffset())
        self.assertEqual(datetime.fromisoformat(formatted).timestamp(), expected)
        self.assertEqual(date_bound("2026-09-29", True), datetime(2026, 9, 30).timestamp())
        self.assertEqual(date_bound("2026-09-29T12:30:00+08:00"), date_bound("2026-09-29T04:30:00Z"))

    def test_calendar_day_end_handles_short_and_long_dst_days(self):
        class SeasonalZone(tzinfo):
            def utcoffset(self, value):
                wall = value.replace(tzinfo=None)
                daylight = datetime(2026, 3, 8, 2) <= wall < datetime(2026, 11, 1, 2)
                return timedelta(hours=-4 if daylight else -5)

            def dst(self, value):
                return self.utcoffset(value) - timedelta(hours=-5)

        class LocalDateTime(datetime):
            def timestamp(self):
                if self.tzinfo is not None:
                    return super().timestamp()
                plain = datetime(self.year, self.month, self.day, self.hour, self.minute, self.second)
                return plain.replace(tzinfo=SeasonalZone()).timestamp()

        with patch("memory.text.datetime", LocalDateTime):
            self.assertEqual(date_bound("2026-03-08", True) - date_bound("2026-03-08"), 23 * 3600)
            self.assertEqual(date_bound("2026-11-01", True) - date_bound("2026-11-01"), 25 * 3600)

    def test_local_date_filter_uses_same_numeric_timeline_as_legacy_data(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "memory.sqlite3")
            inside = store.add(message(source="inside", ts=date_bound("2026-09-29T12:00:00")))
            store.add(message(source="after", ts=date_bound("2026-09-30T00:00:00")))
            result = store.search(scope(), "", 10, start=date_bound("2026-09-29"), end=date_bound("2026-09-29", True))
            self.assertEqual([r["id"] for r in result], [inside])
