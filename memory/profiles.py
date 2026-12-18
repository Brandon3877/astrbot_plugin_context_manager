"""Profile catalogue and native-session ownership; SQLite only, no model calls."""
import hashlib
import json
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

RECEIPT_TTL = 24 * 60 * 60


class ProfileError(ValueError):
    """A concise administrator-facing error."""


class ProfileChanged(ValueError):
    pass


class Profiles:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "profiles.sqlite3"
        with self.connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise RuntimeError("Unsupported profile catalogue version")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS profiles(
                    key TEXT PRIMARY KEY, platform TEXT NOT NULL, bot TEXT NOT NULL,
                    short_id TEXT NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL,
                    created REAL NOT NULL, legacy INTEGER NOT NULL DEFAULT 0,
                    deleted INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(platform,bot,short_id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS live_names
                    ON profiles(platform,bot,name_key) WHERE deleted=0;
                CREATE TABLE IF NOT EXISTS selections(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, profile_key TEXT NOT NULL,
                    epoch INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(platform,bot)
                );
                CREATE TABLE IF NOT EXISTS native_sessions(
                    profile_key TEXT NOT NULL, umo TEXT NOT NULL, cid TEXT NOT NULL,
                    PRIMARY KEY(profile_key,umo)
                );
                CREATE TABLE IF NOT EXISTS native_owners(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, umo TEXT NOT NULL,
                    cid TEXT NOT NULL, profile_key TEXT NOT NULL,
                    PRIMARY KEY(platform,bot,umo,cid)
                );
                CREATE TABLE IF NOT EXISTS native_routes(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, umo TEXT NOT NULL,
                    profile_key TEXT NOT NULL, PRIMARY KEY(platform,bot,umo)
                );
                CREATE TABLE IF NOT EXISTS reply_receipts(
                    platform TEXT NOT NULL, bot TEXT NOT NULL, group_id TEXT NOT NULL,
                    author TEXT NOT NULL, trigger_id TEXT NOT NULL, reply_id TEXT NOT NULL,
                    profile_key TEXT NOT NULL, sent_at REAL NOT NULL,
                    PRIMARY KEY(platform,bot,group_id,author,trigger_id,reply_id)
                );
                CREATE INDEX IF NOT EXISTS receipt_time ON reply_receipts(sent_at);
                PRAGMA user_version=1;
            """)
        self.refresh()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def refresh(self):
        with self.connect() as db:
            self.rows = {r["key"]: dict(r) for r in db.execute("SELECT * FROM profiles")}
            self.selections = {(r["platform"], r["bot"]): (r["profile_key"], r["epoch"])
                               for r in db.execute("SELECT * FROM selections")}

    def active(self, platform, bot):
        owner = (platform, bot)
        if owner not in self.selections:
            key = "d-" + hashlib.sha256(json.dumps(owner).encode()).hexdigest()
            with self.connect() as db:
                db.execute("INSERT OR IGNORE INTO profiles VALUES(?,?,?,?,?,?,?,1,0)",
                           (key, platform, bot, "default", "default", "default", time.time()))
                db.execute("INSERT OR IGNORE INTO selections VALUES(?,?,?,0)", (*owner, key))
            self.refresh()
        key, epoch = self.selections[owner]
        return {**self.rows[key], "epoch": epoch}

    def row(self, key, include_deleted=False):
        row = self.rows.get(key)
        if not row or (row["deleted"] and not include_deleted):
            raise ProfileError("档案已删除或不存在，请用 cm list 查看。")
        return row

    def resolve(self, platform, bot, identifier, include_deleted=False):
        self.active(platform, bot)
        candidates = [r for r in self.rows.values() if (r["platform"], r["bot"]) == (platform, bot)
                      and (include_deleted or not r["deleted"])]
        exact = [r for r in candidates if r["short_id"] == identifier.casefold()]
        named = [r for r in candidates if not r["deleted"] and r["name_key"] == identifier.casefold()]
        rows = exact or named
        if len(rows) != 1:
            raise ProfileError("找不到唯一档案，请用 cm list 中的完整短 ID 或名称。")
        return rows[0]

    def valid(self, scope):
        key = getattr(scope, "profile", "")
        if not key:
            return True
        row = self.rows.get(key)
        return bool(row and not row["deleted"] and
                    (row["platform"], row["bot"]) == (scope.platform, scope.bot) and
                    self.selections.get((scope.platform, scope.bot)) == (key, scope.profile_epoch))

    def file(self, key):
        if not key:
            return self.root / "memory.sqlite3"
        row = self.row(key)
        if row["legacy"]:
            return self.root / "memory.sqlite3"
        # Storage filenames are generated identifiers, never administrator names.
        if not re.fullmatch(r"[0-9a-f]{32}", key):
            raise ProfileError("档案存储标识无效。")
        return self.root / "profiles" / (key + ".sqlite3")

    def live_keys(self):
        return [""] + [r["key"] for r in self.rows.values() if not r["legacy"] and not r["deleted"]]

    def name_available(self, platform, bot, name, excluding=""):
        if not isinstance(name, str) or not 1 <= len(name) <= 64 or not all(c.isalnum() or c in "_-" for c in name):
            raise ProfileError("名称需为 1–64 个文字、数字、下划线或连字符，不能包含空白。")
        if name.casefold() == "default" and self.rows.get(excluding, {}).get("short_id") != "default":
            raise ProfileError("default 为保留名称。")
        for r in self.rows.values():
            if (r["platform"], r["bot"]) != (platform, bot) or r["key"] == excluding:
                continue
            if name.casefold() == r["short_id"] or (not r["deleted"] and name.casefold() == r["name_key"]):
                raise ProfileError("名称与已有档案名称或短 ID 冲突，请换一个名称。")
        return name

    def new(self, platform, bot):
        self.active(platform, bot)
        used = {v for r in self.rows.values() if (r["platform"], r["bot"]) == (platform, bot)
                for v in (r["short_id"], r["name_key"])}
        for attempt in range(100):
            short = secrets.token_hex(2 if attempt < 50 else 3)
            name = "profile_" + short
            if short not in used and name not in used:
                break
        else:
            raise ProfileError("暂未生成可用档案 ID，请重试。")
        key = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO profiles VALUES(?,?,?,?,?,?,?,0,0)",
                       (key, platform, bot, short, name, name.casefold(), time.time()))
            db.execute("UPDATE selections SET profile_key=?,epoch=epoch+1 WHERE platform=? AND bot=?",
                       (key, platform, bot))
        self.refresh()
        return self.active(platform, bot)

    def switch(self, platform, bot, identifier):
        target = self.resolve(platform, bot, identifier)
        active = self.active(platform, bot)
        if target["key"] != active["key"]:
            with self.connect() as db:
                db.execute("UPDATE selections SET profile_key=?,epoch=epoch+1 WHERE platform=? AND bot=?",
                           (target["key"], platform, bot))
            self.refresh()
        return self.active(platform, bot)

    def rename(self, platform, bot, identifier, name):
        target = self.resolve(platform, bot, identifier)
        self.name_available(platform, bot, name, target["key"])
        with self.connect() as db:
            db.execute("UPDATE profiles SET name=?,name_key=? WHERE key=?", (name, name.casefold(), target["key"]))
        self.refresh()
        return self.rows[target["key"]]

    def listing(self, platform, bot, page=1):
        active = self.active(platform, bot)
        rows = sorted((r for r in self.rows.values() if not r["deleted"] and
                       (r["platform"], r["bot"]) == (platform, bot)), key=lambda r: (r["created"], r["key"]))
        pages = max(1, (len(rows) + 19) // 20)
        if not 1 <= page <= pages:
            raise ProfileError(f"页码范围为 1–{pages}。")
        return {"active": active, "rows": rows[(page-1)*20:page*20], "page": page, "pages": pages}

    def session_info(self, key, umo, current_cid=""):
        row = self.row(key)
        with self.connect() as db:
            bound = db.execute("SELECT cid FROM native_sessions WHERE profile_key=? AND umo=?", (key, umo)).fetchone()
            owner = db.execute("SELECT profile_key FROM native_owners WHERE platform=? AND bot=? AND umo=? AND cid=?",
                               (row["platform"], row["bot"], umo, current_cid)).fetchone()
            route = db.execute("SELECT profile_key FROM native_routes WHERE platform=? AND bot=? AND umo=?",
                               (row["platform"], row["bot"], umo)).fetchone()
        return {"cid": bound[0] if bound else "", "owner": owner[0] if owner else "",
                "route": route[0] if route else ""}

    def bind(self, key, umo, cid, route=True):
        row = self.row(key)
        owner = (row["platform"], row["bot"], umo)
        with self.connect() as db:
            existing = db.execute("SELECT profile_key FROM native_owners WHERE platform=? AND bot=? AND umo=? AND cid=?",
                                  (*owner, cid)).fetchone()
            if existing and existing[0] != key:
                raise ProfileError("此 AstrBot 对话已属于另一档案，请新建对话后再试。")
            db.execute("INSERT OR REPLACE INTO native_sessions VALUES(?,?,?)", (key, umo, cid))
            db.execute("INSERT OR IGNORE INTO native_owners VALUES(?,?,?,?,?)", (*owner, cid, key))
            if route:
                db.execute("INSERT OR REPLACE INTO native_routes VALUES(?,?,?,?)", (*owner, key))

    def default(self, platform, bot):
        self.active(platform, bot)
        return next(r for r in self.rows.values() if r["legacy"] and (r["platform"], r["bot"]) == (platform, bot))

    def save_receipt(self, key, reply_id, profile_key):
        # A real QQ recall can arrive after a profile switch or plugin reload.
        row = self.row(profile_key)
        if (row["platform"], row["bot"]) != key[:2]:
            raise ProfileChanged("Reply belongs to a different bot.")
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO reply_receipts VALUES(?,?,?,?,?,?,?,?)",
                       (*key, reply_id, profile_key, time.time()))

    def take_receipts(self, key, since):
        """Claim each physical reply once, including segmented and forwarded sends."""
        where = "platform=? AND bot=? AND group_id=? AND author=? AND trigger_id=?"
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(f"SELECT profile_key,reply_id FROM reply_receipts WHERE {where} AND sent_at>=?",
                              (*key, since)).fetchall()
            db.execute(f"DELETE FROM reply_receipts WHERE {where}", key)
        return [(row["profile_key"], row["reply_id"]) for row in rows]

    def purge_receipts(self, before):
        with self.connect() as db:
            db.execute("DELETE FROM reply_receipts WHERE sent_at<?", (before,))

    def delete_begin(self, platform, bot, identifier):
        row = self.resolve(platform, bot, identifier, include_deleted=True)
        if row["legacy"]:
            raise ProfileError("default 保留升级前的档案，不能删除；可以切换或重命名。")
        if self.active(platform, bot)["key"] == row["key"]:
            raise ProfileError("不能删除当前档案，请先 cm switch 到另一个档案。")
        with self.connect() as db:
            db.execute("UPDATE profiles SET deleted=1 WHERE key=?", (row["key"],))
            db.execute("DELETE FROM native_sessions WHERE profile_key=?", (row["key"],))
            db.execute("DELETE FROM reply_receipts WHERE profile_key=?", (row["key"],))
        self.refresh()
        return self.rows[row["key"]]

    def deletion_files(self, key):
        row = self.row(key, include_deleted=True)
        if not row["deleted"] or row["legacy"] or not re.fullmatch(r"[0-9a-f]{32}", key):
            raise ProfileError("无法删除此档案。")
        folder = self.root / "profiles"
        if folder.is_symlink():
            raise ProfileError("档案目录为链接，请由管理员检查数据目录。")
        root = folder.resolve()
        if root.parent != self.root.resolve():
            raise ProfileError("档案目录无效。")
        path = (root / (key + ".sqlite3")).resolve()
        if path.parent != root:
            raise ProfileError("档案路径无效。")
        for suffix in ("", "-wal", "-shm"):
            target = Path(str(path) + suffix)
            if target.is_symlink():
                raise ProfileError("档案文件为链接，请由管理员检查数据目录。")
            target.unlink(missing_ok=True)

    def native_owned(self, key):
        self.row(key, include_deleted=True)
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT umo,cid FROM native_owners WHERE profile_key=?", (key,))]

    def native_removed(self, key, umo, cid):
        with self.connect() as db:
            db.execute("DELETE FROM native_owners WHERE profile_key=? AND umo=? AND cid=?", (key, umo, cid))

