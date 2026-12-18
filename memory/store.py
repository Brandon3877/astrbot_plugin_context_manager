"""SQLite archive. Every read is filtered before text or vectors leave storage."""

import heapq
import json
import math
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from .text import local_time, terms
from .cards import card_text, expire, public_card, transact


@dataclass(frozen=True)
class Scope:
    platform: str
    bot: str
    group: str
    shared: tuple | None
    cutoff: int
    since: float = 0
    selected_group: str = ""
    exclude_current_group: bool = False
    profile: str = ""
    profile_epoch: int = 0

    def sql(self):
        args = [self.platform, self.bot, self.cutoff, self.since, self.group]
        condition = "m.group_id=?"
        if self.shared is None:
            condition = "1=1"
            args.pop()  # All enabled groups, still within this adapter and bot.
        elif self.shared:
            condition += " OR m.group_id IN (" + ",".join("?" for _ in self.shared) + ")"
            args.extend(self.shared)
        where = "m.platform=? AND m.bot=? AND m.id<=? AND m.ts>=? AND (" + condition + ")"
        where += " AND m.text<>''"
        if self.selected_group:
            # Intersect existing group authorization; a tool cannot widen it.
            where += " AND m.group_id=?"
            args.append(self.selected_group)
        if self.exclude_current_group:
            where += " AND m.group_id<>?"
            args.append(self.group)
        return where, args

    def select(self, mode="current", group_id="", exclude_current_group=False):
        """Narrow this request's authorization; tool arguments cannot widen it."""
        if mode not in ("current", "shared", "group"):
            raise ValueError("search_scope must be current, shared, or group.")
        if not isinstance(group_id, str):
            raise ValueError("group_id must be a QQ group ID string.")
        group_id = group_id.strip()
        if type(exclude_current_group) is not bool:
            raise ValueError("exclude_current_group must be boolean.")
        if exclude_current_group and (mode == "current" or (mode == "group" and group_id == self.group)):
            raise ValueError("Cannot exclude the current group while selecting it.")
        if mode != "group" and group_id:
            raise ValueError("Use search_scope=group with group_id.")
        if mode == "current":
            return replace(self, shared=(), selected_group=self.group, exclude_current_group=False)
        if mode == "group":
            if not group_id or not group_id.isascii() or not group_id.isdecimal():
                raise ValueError("Use a numeric group_id with search_scope=group.")
            if group_id == self.group:
                return replace(self, shared=(), selected_group=self.group, exclude_current_group=False)
        if self.shared == ():
            raise ValueError("Cross-group recall is not permitted for this request.")
        if mode == "group" and self.shared is not None and group_id not in self.shared:
            raise ValueError("The requested group is outside the permitted sharing scope.")
        return replace(self, selected_group=group_id if mode == "group" else "", exclude_current_group=exclude_current_group)


def normalized(vector, dimension):
    if not isinstance(vector, (list, tuple)) or len(vector) != dimension:
        raise ValueError("Embedding dimension mismatch")
    numbers = [float(v) for v in vector]
    if not all(math.isfinite(v) for v in numbers):
        raise ValueError("Non-finite embedding")
    norm = math.sqrt(sum(v * v for v in numbers))
    if not norm or not math.isfinite(norm):
        raise ValueError("Invalid embedding norm")
    return [v / norm for v in numbers]


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4, 5, 6, 7):
                raise RuntimeError("Unsupported memory database version")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS messages(
                    id INTEGER PRIMARY KEY, platform TEXT NOT NULL, bot TEXT NOT NULL,
                    group_id TEXT NOT NULL, source_id TEXT NOT NULL, user_id TEXT NOT NULL,
                    name TEXT NOT NULL, role TEXT NOT NULL, ts REAL NOT NULL,
                    text TEXT NOT NULL, reply_to TEXT NOT NULL DEFAULT '',
                    eligible_key TEXT NOT NULL DEFAULT '', local_time TEXT NOT NULL DEFAULT '',
                    UNIQUE(platform,bot,group_id,source_id)
                );
                CREATE INDEX IF NOT EXISTS group_time ON messages(platform,bot,group_id,ts);
                CREATE INDEX IF NOT EXISTS user_time ON messages(platform,bot,user_id,ts);
                CREATE TABLE IF NOT EXISTS words(
                    term TEXT NOT NULL, message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                    PRIMARY KEY(term,message_id)
                );
                CREATE INDEX IF NOT EXISTS words_message ON words(message_id);
                CREATE TABLE IF NOT EXISTS vectors(
                    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                    model_key TEXT NOT NULL, vector TEXT NOT NULL,
                    PRIMARY KEY(message_id,model_key)
                );
                CREATE TABLE IF NOT EXISTS native_snapshots(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, group_id TEXT NOT NULL,
                    conversation TEXT NOT NULL, captured_at REAL NOT NULL, history TEXT NOT NULL,
                    PRIMARY KEY(platform,bot,group_id,conversation)
                );
                CREATE TABLE IF NOT EXISTS personal_cards(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, user_id TEXT NOT NULL,
                    revision INTEGER NOT NULL, updated_at REAL NOT NULL, content TEXT NOT NULL,
                    PRIMARY KEY(platform,bot,user_id)
                );
                CREATE TABLE IF NOT EXISTS group_cards(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, group_id TEXT NOT NULL,
                    revision INTEGER NOT NULL, updated_at REAL NOT NULL,
                    source_group_id TEXT NOT NULL, content TEXT NOT NULL,
                    PRIMARY KEY(platform,bot,group_id)
                );
                CREATE TABLE IF NOT EXISTS conversation_progress(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, group_id TEXT NOT NULL,
                    conversation TEXT NOT NULL, rounds INTEGER NOT NULL DEFAULT 0,
                    recent_after INTEGER NOT NULL DEFAULT 0, anchor_source TEXT NOT NULL DEFAULT '',
                    completed_keys TEXT NOT NULL DEFAULT '[]',
                    bot_loaded_round INTEGER, group_loaded_round INTEGER,
                    PRIMARY KEY(platform,bot,group_id,conversation)
                );
                CREATE TABLE IF NOT EXISTS personal_load_progress(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, group_id TEXT NOT NULL,
                    conversation TEXT NOT NULL, user_id TEXT NOT NULL, loaded_round INTEGER NOT NULL,
                    PRIMARY KEY(platform,bot,group_id,conversation,user_id)
                );
                CREATE TABLE IF NOT EXISTS bot_cards(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, revision INTEGER NOT NULL,
                    updated_at REAL NOT NULL, source_group_id TEXT NOT NULL, content TEXT NOT NULL,
                    PRIMARY KEY(platform,bot)
                );
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(messages)")}
            if "local_time" not in columns:
                db.execute("ALTER TABLE messages ADD COLUMN local_time TEXT NOT NULL DEFAULT ''")
            if "record_kind" not in columns:
                db.execute("ALTER TABLE messages ADD COLUMN record_kind TEXT NOT NULL DEFAULT 'legacy'")
            # Existing rows keep an empty local_time and retain their UTC display.
            progress_columns = {row["name"] for row in db.execute("PRAGMA table_info(conversation_progress)")}
            for column in ("bot_loaded_round", "group_loaded_round"):
                if column not in progress_columns:
                    db.execute(f"ALTER TABLE conversation_progress ADD COLUMN {column} INTEGER")
            db.execute("PRAGMA user_version=7")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, message, eligible_key=""):
        if not message["text"].strip():
            return None
        fields = ("platform", "bot", "group_id", "source_id", "user_id", "name", "role", "ts", "text", "reply_to")
        with self.connect() as db:
            if message.get("record_kind") in {"notice", "auto_recall"} and message.get("reply_to"):
                author = message.get("recalled_author", message["user_id"])
                original = db.execute(
                    "SELECT id FROM messages WHERE platform=? AND bot=? AND group_id=? AND user_id=? AND source_id=?",
                    (message["platform"], message["bot"], message["group_id"], author,
                     "in:" + message["reply_to"]),
                ).fetchone()
                if original:
                    message = dict(message, text=message["text"] + f" [recalled_memory_id={original[0]}]")
            cur = db.execute(
                "INSERT OR IGNORE INTO messages(" + ",".join(fields) +
                ",eligible_key,local_time,record_kind) VALUES(" + ",".join("?" for _ in range(13)) + ")",
                [message.get(f, "") for f in fields] + [eligible_key, local_time(message["ts"]), message.get("record_kind", "incoming")],
            )
            if cur.rowcount:
                mid = cur.lastrowid
                db.executemany("INSERT INTO words VALUES(?,?)", [(t, mid) for t in terms(message["text"])])
            else:
                mid = db.execute(
                    "SELECT id FROM messages WHERE platform=? AND bot=? AND group_id=? AND source_id=?",
                    [message[f] for f in fields[:4]],
                ).fetchone()[0]
            return mid

    def confirm_sent(self, platform, bot, group, mid):
        with self.connect() as db:
            db.execute("UPDATE messages SET record_kind='sent' WHERE platform=? AND bot=? AND group_id=? "
                       "AND id=? AND role='assistant'", [platform, bot, group, mid])

    def bot_card(self, scope, now, **kwargs):
        return self._reference_card(scope, now, "bot", **kwargs)

    def group_card(self, scope, now, **kwargs):
        return self._reference_card(scope, now, "group", **kwargs)

    def _reference_card(self, scope, now, kind, content=None, expected_revision=None, allowed=None):
        if kind not in {"bot", "group"}:
            raise ValueError("Unknown reference card kind")
        table = "group_cards" if kind == "group" else "bot_cards"
        columns = "platform,bot,group_id" if kind == "group" else "platform,bot"
        where = "platform=? AND bot=?" + (" AND group_id=?" if kind == "group" else "")
        key = [scope.platform, scope.bot] + ([scope.group] if kind == "group" else [])
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if allowed is not None and not allowed():
                raise ValueError("Memory settings changed; reference card operation was cancelled.")
            row = db.execute(f"SELECT * FROM {table} WHERE {where}", key).fetchone()
            revision = row["revision"] if row else 0
            text = row["content"] if row else ""
            stamp = row["updated_at"] if row else 0
            group = row["source_group_id"] if row else ""
            status = "ok"
            if content is not None:
                if expected_revision != revision:
                    status = "revision_conflict"
                elif content == text:
                    status = "unchanged"
                else:
                    text, stamp, group = content, now, scope.group
                    revision += 1
                    db.execute(f"INSERT INTO {table} VALUES({','.join('?' for _ in range(len(key) + 4))}) "
                               f"ON CONFLICT({columns}) DO UPDATE SET "
                               "revision=excluded.revision,updated_at=excluded.updated_at,"
                               "source_group_id=excluded.source_group_id,content=excluded.content",
                               key + [revision, stamp, group, text])
            if allowed is not None and not allowed():
                raise ValueError("Memory settings changed; reference card operation was cancelled.")
            return {"status": status, "bot_id": scope.bot,
                    **({"group_id": scope.group} if kind == "group" else {}), "revision": revision, "content": text,
                    "characters": len(text), "source_group_id": group,
                    "updated_local": local_time(stamp) if stamp else ""}

    def snapshot(self, platform, bot, group, conversation, history, captured_at):
        """Preserve the first native history before the core saves our trimmed copy.

        Native messages lack reliable group-speaker attribution and therefore are
        backups, not searchable user evidence. INSERT OR IGNORE keeps the original.
        """
        with self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO native_snapshots VALUES(?,?,?,?,?,?)",
                [platform, bot, group, conversation, captured_at,
                 json.dumps(history, ensure_ascii=False, separators=(",", ":"))],
            )

    def conversation_progress(self, scope, conversation, user=""):
        key = [scope.platform, scope.bot, scope.group, conversation]
        with self.connect() as db:
            row = db.execute("SELECT * FROM conversation_progress WHERE platform=? AND bot=? AND group_id=? AND conversation=?", key).fetchone()
            loaded = db.execute("SELECT loaded_round FROM personal_load_progress WHERE platform=? AND bot=? AND group_id=? AND conversation=? AND user_id=?", key + [user]).fetchone()
            after = row["recent_after"] if row else 0
            if after:
                anchor = db.execute("SELECT source_id FROM messages WHERE platform=? AND bot=? AND group_id=? AND id=?", key[:3] + [after]).fetchone()
                # Retention can remove the boundary; SQLite IDs can then be reused.
                # Fall back to the bounded recent window rather than skip new data.
                if not anchor or anchor[0] != row["anchor_source"] or after > scope.cutoff:
                    after = 0
            return {"rounds": row["rounds"] if row else 0, "recent_after": after,
                    "loaded_round": loaded[0] if loaded else None,
                    "card_loaded_rounds": {kind: row[kind + "_loaded_round"] if row else None
                                           for kind in ("bot", "group")}}

    def complete_round(self, scope, conversation, request_key, observed_round, loaded_user="", allowed=None, loaded_cards=()):
        key = [scope.platform, scope.bot, scope.group, conversation]
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if allowed is not None and not allowed():
                return False
            db.execute("INSERT OR IGNORE INTO conversation_progress(platform,bot,group_id,conversation) VALUES(?,?,?,?)", key)
            row = db.execute("SELECT * FROM conversation_progress WHERE platform=? AND bot=? AND group_id=? AND conversation=?", key).fetchone()
            completed = json.loads(row["completed_keys"])
            if request_key in completed:
                return False
            completed = (completed + [request_key])[-256:]
            trigger = scope.cutoff + 1
            anchor = db.execute("SELECT source_id FROM messages WHERE platform=? AND bot=? AND group_id=? AND id=?", key[:3] + [trigger]).fetchone()
            after, source = row["recent_after"], row["anchor_source"]
            if trigger >= after or not db.execute("SELECT 1 FROM messages WHERE platform=? AND bot=? AND group_id=? AND id=? AND source_id=?", key[:3] + [after, source]).fetchone():
                after, source = (trigger, anchor[0]) if anchor else (0, "")
            db.execute("UPDATE conversation_progress SET rounds=rounds+1,recent_after=?,anchor_source=?,completed_keys=? WHERE platform=? AND bot=? AND group_id=? AND conversation=?",
                       [after, source, json.dumps(completed, separators=(",", ":"))] + key)
            if loaded_user:
                db.execute("INSERT INTO personal_load_progress VALUES(?,?,?,?,?,?) ON CONFLICT(platform,bot,group_id,conversation,user_id) DO UPDATE SET loaded_round=MAX(loaded_round,excluded.loaded_round)",
                           key + [loaded_user, observed_round])
            # Commit only cards actually supplied on a completed request. A late
            # response must not move a newer card's loading marker backwards.
            for kind in ("bot", "group"):
                if kind in loaded_cards:
                    column = kind + "_loaded_round"
                    db.execute(f"UPDATE conversation_progress SET {column}=MAX(COALESCE({column},0),?) "
                               "WHERE platform=? AND bot=? AND group_id=? AND conversation=?",
                               [observed_round] + key)
            if allowed is not None and not allowed():
                db.rollback()
                return False
            return True

    def recent(self, scope, limit, after=0):
        where, args = scope.sql()
        with self.connect() as db:
            rows = db.execute(
                f"SELECT m.* FROM messages m WHERE {where} AND m.group_id=? AND m.id>? ORDER BY m.id DESC LIMIT ?",
                args + [scope.group, after, limit],
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def literal_search(self, scope, expression, limit, user="", start=None, end=None):
        where, args = scope.sql()
        for condition, value in (("m.user_id=?", user or None), ("m.ts>=?", start), ("m.ts<?", end)):
            if value is not None:
                where += " AND " + condition
                args.append(value)
        with self.connect() as db:
            if expression is not None:
                if expression.anchors:
                    slots = ",".join("?" for _ in expression.anchors)
                    where += f" AND m.id IN (SELECT message_id FROM words WHERE term IN ({slots}))"
                    args.extend(expression.anchors)
                db.create_function("match_offset", 1, expression.find)
                where += " AND match_offset(m.text)>=0"
            rows = db.execute(f"SELECT m.* FROM messages m WHERE {where} "
                              "ORDER BY m.ts DESC,m.id DESC LIMIT ?", args + [limit])
            result = [dict(row) for row in rows]
        if expression is not None:
            for row in result:
                row["_offset"] = max(0, expression.find(row["text"]) - 80)
        return result

    def search(self, scope, query, limit, user="", start=None, end=None):
        where, args = scope.sql()
        if user:
            where += " AND m.user_id=?"
            args.append(user)
        if start is not None:
            where += " AND m.ts>=?"
            args.append(start)
        if end is not None:
            where += " AND m.ts<?"
            args.append(end)
        tokens = terms(query)[:64]
        with self.connect() as db:
            if tokens:
                slots = ",".join("?" for _ in tokens)
                # Weighted overlap favors Chinese bigrams/words over individual characters.
                rows = db.execute(
                    f"SELECT m.*, SUM(CASE WHEN length(w.term)>1 THEN 2 ELSE 1 END) AS score "
                    f"FROM words w JOIN messages m ON m.id=w.message_id WHERE w.term IN ({slots}) "
                    f"AND {where} GROUP BY m.id ORDER BY score DESC,m.ts DESC,m.id DESC LIMIT ?",
                    tokens + args + [limit],
                ).fetchall()
            else:
                if query.strip():
                    return []
                rows = db.execute(
                    f"SELECT m.* FROM messages m WHERE {where} ORDER BY m.ts DESC,m.id DESC LIMIT ?",
                    args + [limit],
                ).fetchall()
            return [dict(row) for row in rows]

    def recent_user_page(self, scope, user, limit, start=None, end=None, before=None):
        where, args = scope.sql()
        where += " AND m.user_id=?"
        args.append(user)
        for condition, value in (("m.ts>=?", start), ("m.ts<?", end)):
            if value is not None:
                where += " AND " + condition
                args.append(value)
        if before is not None:
            where += " AND (m.ts<? OR (m.ts=? AND m.id<?))"
            args.extend([before[0], before[0], before[1]])
        with self.connect() as db:
            return [dict(r) for r in db.execute(
                f"SELECT m.* FROM messages m WHERE {where} ORDER BY m.ts DESC,m.id DESC LIMIT ?",
                args + [limit + 1],
            )]

    def around(self, scope, mid, radius=3):
        where, args = scope.sql()
        with self.connect() as db:
            anchor = db.execute(f"SELECT m.* FROM messages m WHERE {where} AND m.id=?", args + [mid]).fetchone()
            if anchor is None:
                return []
            # Once an anchor in a permitted group is found, neighboring speakers in
            # that same permitted source group are allowed to explain the exchange.
            base = "platform=? AND bot=? AND group_id=? AND id<=? AND ts>=? AND text<>''"
            values = [scope.platform, scope.bot, anchor["group_id"], scope.cutoff, scope.since]
            before = db.execute(
                f"SELECT * FROM messages WHERE {base} AND id<=? ORDER BY id DESC LIMIT ?",
                values + [mid, radius + 1],
            ).fetchall()
            after = db.execute(
                f"SELECT * FROM messages WHERE {base} AND id>? ORDER BY id LIMIT ?",
                values + [mid, radius],
            ).fetchall()
            return [dict(r) for r in list(reversed(before)) + list(after)]

    def pending(self, key, groups, backfill, limit=8):
        where, args = "m.text<>''", [key]
        if groups:
            where += " AND m.group_id IN (" + ",".join("?" for _ in groups) + ")"
            args.extend(groups)
        if not backfill:
            where += " AND m.eligible_key=?"
            args.append(key)
        with self.connect() as db:
            return [dict(r) for r in db.execute(
                f"SELECT m.* FROM messages m LEFT JOIN vectors v ON v.message_id=m.id AND v.model_key=? "
                f"WHERE v.message_id IS NULL AND {where} ORDER BY m.id LIMIT ?",
                args + [limit],
            )]

    def put_vector(self, mid, key, vector):
        with self.connect() as db:
            # A retention cleanup can delete the source while a remote request runs.
            db.execute(
                "INSERT OR REPLACE INTO vectors SELECT id,?,? FROM messages WHERE id=?",
                [key, json.dumps(vector, separators=(",", ":")), mid],
            )

    def semantic(self, scope, key, vector, limit, user="", start=None, end=None):
        where, args = scope.sql()
        for condition, value in (("m.user_id=?", user or None), ("m.ts>=?", start), ("m.ts<?", end)):
            if value is not None:
                where += " AND " + condition
                args.append(value)
        best = []
        with self.connect() as db:
            cursor = db.execute(
                f"SELECT m.*,v.vector FROM vectors v JOIN messages m ON m.id=v.message_id "
                f"WHERE v.model_key=? AND {where}", [key] + args,
            )
            for row in cursor:
                stored = json.loads(row["vector"])
                if len(stored) != len(vector):
                    continue
                score = sum(a * b for a, b in zip(stored, vector))
                if score <= 0:
                    continue
                entry = (score, row["id"], dict(row))
                if len(best) < limit:
                    heapq.heappush(best, entry)
                elif entry[:2] > best[0][:2]:
                    heapq.heapreplace(best, entry)
        return [{k: v for k, v in row.items() if k != "vector"} for _, _, row in sorted(best, reverse=True)]

    def personal_card(self, *args, **kwargs):
        return transact(self, *args, **kwargs)

    def preview_personal_card(self, scope, user, now, draft_days, retention_days):
        """Display the live sections without committing expiry or advancing the revision."""
        with self.connect() as db:
            row = db.execute("SELECT revision,updated_at,content FROM personal_cards "
                             "WHERE platform=? AND bot=? AND user_id=?",
                             (scope.platform, scope.bot, user)).fetchone()
        if row is None:
            return ""
        live = expire(json.loads(row["content"]), row["updated_at"], now, draft_days, retention_days)
        return card_text(public_card(user, row["revision"], live))

    def purge_cards(self, now, draft_days, retention_days, allowed=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if allowed is not None and not allowed():
                return
            for row in db.execute("SELECT * FROM personal_cards WHERE content<>'{}'").fetchall():
                content = json.loads(row["content"])
                live = expire(content, row["updated_at"], now, draft_days, retention_days)
                if live != content:
                    db.execute("UPDATE personal_cards SET content=?,revision=revision+1 "
                               "WHERE platform=? AND bot=? AND user_id=?",
                               [json.dumps(live, ensure_ascii=False), row["platform"], row["bot"], row["user_id"]])
            if allowed is not None and not allowed():
                db.rollback()

    def purge(self, before):
        with self.connect() as db:
            count = db.execute("DELETE FROM messages WHERE ts<?", [before]).rowcount
            db.execute("DELETE FROM native_snapshots WHERE captured_at<?", [before])
            return count
