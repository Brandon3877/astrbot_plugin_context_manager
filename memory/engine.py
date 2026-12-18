"""Async orchestration, bounded recall, and optional embedding jobs."""

import asyncio
import functools
import json
import time
import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

from .store import Store, normalized
from .profiles import Profiles, ProfileChanged, RECEIPT_TTL
from .query import parse_query, QueryError
from .presentation import CARD_REPLY, render_result, notice
from .language import language, choose, request_header, history_limits
from .cards import card_text, validate_content
from .text import MARKER, clip, date_bound, local_time, locate_matches, pack, plain, public_message, automatic_match


@dataclass
class RecallState:
    scope: object
    signature: str
    language: str = "zh"
    message_limit: int = 4000
    local_limit: int = 30000
    cross_limit: int = 60000
    seen: set = field(default_factory=set)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cursors: dict = field(default_factory=dict)
    conversation: str = ""
    request_key: str = ""
    observed_round: int = 0
    loaded_user: str = ""
    loaded_cards: set = field(default_factory=set)
    automatic: dict = field(default_factory=dict)
    completed: bool = False


class Engine:
    def __init__(self, path, settings, embedding, warn):
        self.path = Path(path)
        self.settings = settings
        self.embedding = embedding
        self.warn = warn
        self.store = None
        self.catalog = None
        self.profile_stores = {}
        self.index_cursor = 0
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="context-memory")
        self.init_lock = asyncio.Lock()
        self.remote_slots = asyncio.Semaphore(2)
        self.remote_tasks = set()
        self.monitor = None
        self.index_task = None
        self.closed = False
        self.signature = None
        self.last_purge = 0
        self.last_retention = None
        self.last_card_purge = 0
        self.last_receipt_purge = None
        self.index_retry_at = 0

    def _catalog(self):
        if self.catalog is None:
            self.catalog = Profiles(self.path.parent)
        return self.catalog

    async def profile(self, method, *args, **kwargs):
        if self.closed:
            raise RuntimeError("Memory engine is closed")
        def run():
            catalog = self._catalog()
            try:
                value = getattr(catalog, method)(*args, **kwargs)
            except Exception:
                # If a durable mutation succeeded but refresh failed, reload
                # selection from disk before serving another request.
                if method in {"new", "switch", "rename", "delete_begin", "bind", "native_removed"}:
                    self.catalog = None
                raise
            if method == "delete_begin":
                self.profile_stores.pop(value["key"], None)
            return value
        return await asyncio.get_running_loop().run_in_executor(self.pool, run)

    def profile_current(self, scope):
        return not getattr(scope, "profile", "") or bool(self.catalog and self.catalog.valid(scope))

    def _store_for(self, key):
        catalog = self._catalog()
        path = self.path if not key or catalog.row(key)["legacy"] else catalog.file(key)
        if path == self.path:
            if self.store is None:
                self.store = Store(path)
            return self.store
        if key not in self.profile_stores:
            self.profile_stores[key] = Store(path)
        return self.profile_stores[key]

    def _dispatch(self, method, args, kwargs):
        catalog = self._catalog()
        key = kwargs.pop("_profile", "")
        first = args[0] if args else None
        scope = first if hasattr(first, "profile") else None
        if scope is not None:
            key = scope.profile
            if method != "complete_round" and not self.profile_current(scope):
                raise ProfileChanged("Memory profile changed; start a new request.")
        if isinstance(first, dict):
            key = first.get("profile_key", key)
        if key:
            row = catalog.row(key)
            owner = (scope.platform, scope.bot) if scope else (
                (first.get("platform"), first.get("bot")) if isinstance(first, dict) else None)
            if owner and owner != (row["platform"], row["bot"]):
                raise ProfileChanged("Memory profile changed; start a new request.")
        # Maintenance covers each independent archive, including inactive profiles.
        if method in {"purge", "purge_cards", "pending"} and not key:
            keys = catalog.live_keys()
            if method == "pending":
                shift = self.index_cursor % len(keys)
                keys = keys[shift:] + keys[:shift]
                self.index_cursor += 1
            total, found = 0, []
            for profile_key in keys:
                result = getattr(self._store_for(profile_key), method)(*args, **kwargs)
                if method == "pending":
                    found.extend(dict(r, _profile=profile_key) for r in result)
                    if found:
                        return found
                elif isinstance(result, int):
                    total += result
            return found if method == "pending" else total
        return getattr(self._store_for(key), method)(*args, **kwargs)

    async def db(self, method, *args, **kwargs):
        if self.closed:
            raise RuntimeError("Memory engine is closed")
        return await asyncio.get_running_loop().run_in_executor(
            self.pool, functools.partial(self._dispatch, method, args, kwargs)
        )

    def start(self):
        if self.monitor is None:
            self.monitor = asyncio.create_task(self._maintain())

    def current(self):
        cfg = self.settings()
        signature = cfg.signature if cfg else None
        if signature != self.signature:
            self.signature = signature
            self.index_retry_at = 0
            if self.index_task:
                self.index_task.cancel()
            for task in tuple(self.remote_tasks):
                task.cancel()
        return cfg

    def descriptor(self, cfg):
        if not cfg or not cfg.enabled or not cfg.get("semantic_search", "enabled"):
            return None
        try:
            return self.embedding(cfg)
        except Exception:
            self.warn("embedding_config", "嵌入提供商不可用，请检查提供商 ID、类型和向量维度；继续使用关键词检索。")
            return None

    async def record(self, message):
        cfg = self.current()
        if not cfg or not cfg.group_enabled(message["group_id"]):
            return None
        descriptor = self.descriptor(cfg)
        return await self.db("add", message, descriptor[0] if descriptor else "")

    async def embed(self, cfg, descriptor, text):
        key, provider, dimension = descriptor

        async def call():
            async with self.remote_slots:
                current = self.current()
                if not current or current.signature != cfg.signature:
                    raise asyncio.CancelledError
                # Bound embedding inputs separately from the complete source archive.
                return normalized(await provider.get_embedding(clip(text, 6000)), dimension)

        task = asyncio.create_task(call())
        self.remote_tasks.add(task)
        try:
            return await asyncio.wait_for(task, cfg.get("semantic_search", "timeout_seconds"))
        finally:
            self.remote_tasks.discard(task)

    async def search(self, cfg, scope, query, user="", start=None, end=None, *, meaning_only=False):
        """Hybrid retrieval for automatic recall, or explicit vector lookup."""
        limit = cfg.get("retrieval", "result_limit")
        lexical = [] if meaning_only else locate_matches(
            await self.db("search", scope, query, limit, user, start, end), query)
        descriptor = self.descriptor(cfg)
        if not descriptor or not query.strip():
            if meaning_only:
                raise QueryError("Semantic lookup needs an enabled embedding provider and a nonempty query.")
            return lexical
        try:
            vector = await self.embed(cfg, descriptor, query)
            current = self.current()
            if not current or current.signature != cfg.signature or not self.profile_current(scope) or self.descriptor(current) is None:
                return []
            if self.descriptor(current)[0] != descriptor[0]:
                if meaning_only:
                    raise QueryError("Semantic lookup is unavailable. Try a keyword query.")
                return lexical
            semantic = await self.db("semantic", scope, descriptor[0], vector, limit, user, start, end)
        except asyncio.CancelledError:
            current = self.current()
            if self.closed or (current and current.signature == cfg.signature):
                raise
            return []
        except Exception:
            if meaning_only:
                raise QueryError("Semantic lookup is unavailable. Try a keyword query.") from None
            self.warn("embedding_search", "语义检索超时或失败，本次改用关键词结果。")
            return lexical
        if meaning_only:
            return locate_matches(semantic, query)
        # Reciprocal rank fusion avoids comparing incompatible lexical/cosine scores.
        scores, rows = {}, {}
        for ranking in (lexical, semantic):
            for rank, row in enumerate(ranking, 1):
                mid = row["id"]
                rows[mid] = row
                scores[mid] = scores.get(mid, 0) + 1 / (60 + rank)
        return locate_matches(
            [rows[mid] for mid in sorted(scores, key=lambda m: (scores[m], m), reverse=True)[:limit]], query
        )

    async def prepare(self, cfg, scope, native, query,
                      current_event="", current_user="", conversation="", request_key="", visible_tools=()):
        # Native history and requested automatic additions are separate. The core
        # handles the complete provider window using its token/context machinery.
        lang = language(cfg)
        state = RecallState(scope, cfg.signature, lang,
                            cfg.get("retrieval", "message_max_characters"),
                            cfg.get("retrieval", "response_max_characters"),
                            max(cfg.get("retrieval", "response_max_characters"),
                                cfg.get("cross_group", "response_max_characters")),
                            conversation=conversation, request_key=request_key)
        additions = []
        progress = {"rounds": 0, "recent_after": 0, "loaded_round": None,
                    "card_loaded_rounds": {"bot": None, "group": None}}
        if conversation:
            try:
                progress = await self.db("conversation_progress", scope, conversation, current_user)
            except Exception:
                self.warn("auto_progress", "自动载入计数暂时不可用，本次按首次会话提供内容；不会阻止其他记忆来源。")
        state.observed_round = progress["rounds"]

        def append(title, content):
            additions.append(title + "\n" + content + "\n")

        if current_event:
            event_text = current_event.replace("[Poke / 戳一戳:", choose(lang, "[戳一戳:", "[Poke:"))
            append(choose(lang, "这次发生的事件：", "Current event:"), event_text)
        # For duplicate checks only. In AstrBot-managed mode the original
        # history can be large and must never be normalized or edited here.
        existing = set()
        if cfg.get("context", "recent_group_enabled") or cfg.get("retrieval", "automatic_enabled"):
            existing = {
                (m.get("role"), plain(m.get("content", "")).strip())
                for m in (native or ()) if isinstance(m, dict)
            }
        if cfg.get("context", "recent_group_enabled"):
            try:
                limit = cfg.get("context", "recent_message_limit")
                recent = await self.db("recent", scope.select(), limit + 1, after=progress["recent_after"])
                rows = []
                for r in recent:
                    # After a known boundary, a new human message can repeat old
                    # words but still matter. Only duplicate bot replies are skipped.
                    represented = (r["role"], r["text"].strip()) in existing
                    if represented and (not progress["recent_after"] or (r["role"] == "assistant" and r["user_id"] == scope.bot)):
                        state.seen.add(r["id"])
                    else:
                        rows.append(r)
                payload = self._history_payload(state, list(reversed(rows))[:limit], state.local_limit,
                                                {"truncated": False})
                payload.pop("limits", None)
                payload["messages"].reverse()
                payload["truncated"] = len(recent) > limit or len(payload["messages"]) < len(rows) or any(
                    r["next_offset"] is not None for r in payload["messages"])
                state.automatic["recent_group"] = len(payload["messages"])
                if payload["messages"]:
                    append(choose(lang, "近期群聊（从早到晚）：", "Recent group messages (oldest first):"),
                           json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
                    state.seen.update(r["memory_id"] for r in payload["messages"])
            except Exception:
                state.automatic["recent_group"] = "error"
                self.warn("auto_recent", "自动群聊记录读取失败，其他自动来源和按需工具继续可用。")
        for kind, zh, en in (
            ("group", "本群卡片：", "Current group card:"),
            ("bot", "LLM 全局卡片：", "Bot-wide card:"),
            ("personal", "当前成员的个人卡片：", "Current member's personal card:"),
        ):
            section = kind + "_context"
            if not cfg.get(section, "enabled") or not cfg.get(section, "automatic_enabled"):
                state.automatic[section] = "disabled"
                continue
            if kind == "personal":
                if not current_user:
                    state.automatic[section] = "no_user"
                    continue
                last = progress["loaded_round"]
            else:
                last = progress["card_loaded_rounds"][kind]
            if cfg.get(section, "automatic_interval_enabled") and last is not None and progress["rounds"] - last < cfg.get(section, "automatic_interval_rounds"):
                state.automatic[section] = "interval_wait"
                continue
            try:
                if kind == "personal":
                    card = await self._card(cfg, scope, current_user)
                    note = self._card_page(card, 0) if card["sections"] else ""
                else:
                    card = await self._reference_card(cfg, scope, kind)
                    note = self._bot_card_page(card, 0, kind=kind) if card["content"] else ""
                state.automatic[section] = "loaded" if note else "empty"
                if note:
                    append(choose(lang, zh, en), note)
                    if kind == "personal":
                        state.loaded_user = current_user
                    else:
                        state.loaded_cards.add(kind)
            except Exception:
                state.automatic[section] = "error"
                self.warn("auto_" + kind, "一类自动卡片读取失败，其他自动来源和按需工具继续可用。")
        if cfg.get("retrieval", "automatic_enabled") and automatic_match(query, query):
            try:
                rows = await self.search(cfg, scope.select(), query)
                rows = [r for r in rows if r["id"] not in state.seen
                        and (r["role"], r["text"].strip()) not in existing and automatic_match(query, r["text"])][:3]
                recalled, ids = pack(rows, 1024)
                state.automatic["retrieval"] = len(ids)
                if ids:
                    append(choose(lang, "可能用得上的旧消息：", "Possibly relevant older messages:"), recalled)
            except Exception:
                state.automatic["retrieval"] = "error"
                self.warn("auto_retrieval", "自动旧记忆检索失败，其他自动来源和按需工具继续可用。")
        header = request_header(lang, scope, current_user, visible_tools, bool(additions))
        block = MARKER + "\n" + header + "".join(additions) if header else ""
        return block, state

    async def complete(self, state):
        if state is None or not state.conversation or not state.request_key:
            return False
        async with state.lock:
            if state.completed:
                return False
            def allowed():
                current = self.settings()
                return bool(current and current.group_enabled(state.scope.group))
            counted = await self.db("complete_round", state.scope, state.conversation, state.request_key,
                                    state.observed_round, state.loaded_user, allowed=allowed,
                                    loaded_cards=tuple(state.loaded_cards))
            state.completed = True
            return counted

    @staticmethod
    def _status(state, text):
        return render_result({"status": text}, state.language)

    def _unavailable(self):
        return notice("No recall context is available for this request.", language(self.current()))

    @staticmethod
    def _payload_response(state, payload):
        # Cards and status replies are never charged against search/history limits.
        return render_result(payload, state.language)

    @staticmethod
    def _history_payload(state, rows, maximum, metadata=None):
        """Fit a contiguous prefix; only message text may be excerpted."""
        payload = {"messages": [], **(metadata or {})}
        payload["limits"] = history_limits(state.language, state.message_limit, maximum)
        selected = []
        for row in rows:
            entry = public_message(row, max_characters=state.message_limit)
            # Fit JSON escaping and the language-specific footer, not just raw text.
            if len(render_result({**payload, "messages": selected + [entry]}, state.language)) > maximum:
                if selected:
                    break
                low, high, best = 1, len(entry["text"]), None
                while low <= high:
                    size = (low + high) // 2
                    candidate = public_message(row, max_characters=size)
                    if len(render_result({**payload, "messages": [candidate]}, state.language)) <= maximum:
                        best, low = candidate, size + 1
                    else:
                        high = size - 1
                if best is None:
                    break
                entry = best
            selected.append(entry)
        payload["messages"] = selected
        return payload

    async def recall(self, state, action, query="", user="", start="", end="", mid=0, radius=3, offset=0,
                     search_scope="current", group_id="", exclude_current_group=False, limit=50, cursor="", semantic=False):
        if state is None:
            return self._unavailable()
        if not self.profile_current(state.scope):
            return self._status(state, "Memory profile changed; start a new request.")
        async with state.lock:
            cfg = self.current()
            if not cfg or not cfg.enabled or cfg.signature != state.signature or not cfg.get("retrieval", "tools_enabled"):
                return self._status(state, "Memory settings changed or tools are disabled.")
            if not isinstance(user, str):
                return self._status(state, "Use a numeric QQ user ID string; never invent an ID.")
            user = user.strip()
            if user and (not user.isascii() or not user.isdecimal()):
                return self._status(state, "Use a numeric QQ user ID string; never invent an ID.")
            try:
                authorized = state.scope
                if not cfg.get("cross_group", "enabled"):
                    authorized = replace(authorized, shared=())
                selected = authorized.select(search_scope, group_id, exclude_current_group)
            except ValueError as exc:
                return self._status(state, str(exc))
            is_cross = selected.selected_group != state.scope.group
            try:
                lower, upper = date_bound(start), date_bound(end, True)
                if lower is not None and upper is not None and lower >= upper:
                    return self._status(state, "The start date must be earlier than the end date.")
                days = cfg.get("storage", "retention_days")
                scope = replace(selected, since=time.time() - days * 86400 if days else 0)
                if action == "around":
                    if type(mid) is not int or type(radius) is not int or not 0 <= radius <= 5 or type(offset) is not int or offset < 0:
                        return self._status(state, "Use an integer memory ID, radius 0–5, and a nonnegative character offset.")
                elif action == "user" and not user:
                    return self._status(state, "A QQ user ID is required.")
                elif action not in ("search", "user"):
                    return self._status(state, "Unknown memory action.")
                if not isinstance(query, str) or type(semantic) is not bool:
                    raise QueryError("Use text for query and a boolean for semantic.")
                if semantic and len(query) > 2000:
                    raise QueryError("Shorten the query to 2000 characters.")
                recent_mode = action == "user" and not semantic and not query.strip()
                more_matches = False
                if cursor and not recent_mode:
                    return self._status(state, "Pagination is only available for user lookup with an empty query.")
                if recent_mode:
                    if type(limit) is not int or limit < 1 or not isinstance(cursor, str):
                        return self._status(state, "Use a positive integer limit and a cursor string.")
                    page_key = (user, start, end, search_scope, group_id, exclude_current_group)
                    page = state.cursors.get(cursor) if cursor else None
                    if cursor and (page is None or page[0] != page_key):
                        return self._status(state, "Invalid cursor: keep the same user, dates and scope within this reply.")
                if action == "around":
                    rows = await self.db("around", scope, mid, radius)
                    if offset:
                        rows = [dict(row, _offset=offset) for row in rows if row["id"] == mid]
                elif recent_mode:
                    rows = await self.db("recent_user_page", scope, user,
                                         min(limit, cfg.get("retrieval", "recent_user_limit")), lower, upper,
                                         page[1] if page else None)
                elif semantic:
                    rows = await self.search(cfg, scope, query, user, lower, upper, meaning_only=True)
                else:
                    expression = parse_query(query)
                    cap = cfg.get("retrieval", "result_limit")
                    rows = await self.db("literal_search", scope, expression, cap + 1, user, lower, upper)
                    more_matches = len(rows) > cap
                    rows = rows[:cap]
            except QueryError as exc:
                return self._status(state, str(exc))
            except (ValueError, TypeError, OverflowError):
                return self._status(state, "Use valid ISO dates, QQ IDs and numeric memory IDs.")
            except Exception:
                self.warn("recall", "记忆工具暂时不可用，请检查存储或提供商设置。")
                return self._status(state, "Memory lookup failed; do not invent missing evidence.")
            current = self.current()
            if not current or current.signature != state.signature or not self.profile_current(state.scope):
                return self._status(state, "Memory settings changed; results were discarded.")
            if recent_mode:
                return self._recent_response(state, rows, limit, cfg.get("retrieval", "recent_user_limit"),
                                             page_key, cursor, state.cross_limit if is_cross else state.local_limit)
            per_call = state.cross_limit if is_cross else state.local_limit
            # Keep the requested anchor readable even when neighbours fill a page.
            if action == "around":
                rows.sort(key=lambda row: (row["id"] != mid, row["ts"], row["id"]))
            metadata = {"returned_count": len(rows), "truncated": False}
            if action != "around" and not semantic:
                metadata["more_matches"] = more_matches
            payload = self._history_payload(state, rows, per_call, metadata)
            payload["returned_count"] = len(payload["messages"])
            if "more_matches" in payload:
                payload["more_matches"] = more_matches or len(payload["messages"]) < len(rows)
            payload["truncated"] = more_matches or len(payload["messages"]) < len(rows) or any(
                r["next_offset"] is not None for r in payload["messages"])
            if action == "around":
                ordering = {row["id"]: (row["ts"], row["id"]) for row in rows}
                payload["messages"].sort(key=lambda row: ordering[row["memory_id"]])
            return render_result(payload, state.language)

    def _recent_response(self, state, rows, requested, maximum, key, cursor, per_call):
        token = secrets.token_hex(12)
        effective = min(requested, maximum)
        # Reserve the largest envelope, including a cursor, before fitting records.
        reserve = {"requested_count": requested, "effective_limit": effective,
                   "returned_count": effective, "budget_limited": False,
                   "has_more": False, "next_cursor": token}
        payload = self._history_payload(state, rows[:effective], per_call, reserve)
        count = len(payload["messages"])
        payload.update(returned_count=count, has_more=len(rows) > count,
                       budget_limited=count < min(len(rows), effective), next_cursor=None)
        if payload["has_more"] and count:
            last = rows[count - 1]
            state.cursors[token] = (key, (last["ts"], last["id"]))
            payload["next_cursor"] = token
        return render_result(payload, state.language)

    async def _card(self, cfg, scope, user, **kwargs):
        return await self.db("personal_card", scope, user, time.time(),
                             cfg.get("personal_context", "draft_days"),
                             cfg.get("personal_context", "retention_days"),
                             allowed=lambda: self._cards_allowed(cfg, scope), **kwargs)

    def _cards_allowed(self, cfg, scope=None):
        current = self.settings()
        return bool(current and current.signature == cfg.signature and current.enabled
                    and current.get("personal_context", "enabled") and (scope is None or self.profile_current(scope)))

    @staticmethod
    def _card_page(card, offset=0):
        text = card_text(card)
        return json.dumps({"personal_context": {
            "user_id": card["user_id"], "revision": card["revision"], "characters": card["characters"],
            "sources": card["sources"], "content": text[offset:], "offset": offset,
            "total_text_characters": len(text), "next_offset": None, "omitted": False,
        }}, ensure_ascii=False, separators=(",", ":"))

    async def personal(self, state, user, update=False, expected_revision=0,
                       confirmed="", current_work="", tentative="", clear=False, offset=0):
        if state is None:
            return self._unavailable()
        if not self.profile_current(state.scope):
            return self._status(state, "Memory profile changed; start a new request.")
        async with state.lock:
            cfg = self.current()
            if not cfg or not cfg.enabled or cfg.signature != state.signature or not cfg.group_enabled(state.scope.group):
                return self._status(state, "Memory settings changed or conversation is disabled.")
            if not cfg.get("personal_context", "enabled"):
                return self._status(state, "Global personal context is disabled.")
            if update:
                if not cfg.get("personal_context", "updates_enabled"):
                    return self._status(state, "Personal context updates are disabled.")
            try:
                if not isinstance(user, str) or not user or not user.isascii() or not user.isdecimal():
                    raise ValueError("Use a known numeric QQ ID string; never invent an ID.")
                if type(offset) is not int or offset < 0:
                    raise ValueError("Use a nonnegative character offset.")
                if update:
                    if type(expected_revision) is not int or expected_revision < 0 or type(clear) is not bool:
                        raise ValueError("Use the revision from the latest card read and a boolean clear flag.")
                    values = validate_content(confirmed, current_work, tentative,
                                              cfg.get("personal_context", "max_characters"))
                    if clear and any(values.values()):
                        raise ValueError("To clear a global card, use clear=true with all sections empty.")
                    if not clear and not any(values.values()):
                        raise ValueError("Use clear=true to explicitly clear the global card in all groups.")
                    card = await self._card(cfg, state.scope, user, values=values, expected_revision=expected_revision)
                    payload = {"status": card["status"], "user_id": user,
                               "revision": card["revision"], "characters": card["characters"]}
                    if card["status"] == "revision_conflict":
                        payload["instruction"] = "Read the current card, merge relevant changes, and retry with its revision."
                    else:
                        payload["instruction"] = CARD_REPLY
                    return self._payload_response(state, payload)
                card = await self._card(cfg, state.scope, user)
                current = self.current()
                if not current or current.signature != state.signature or not self.profile_current(state.scope):
                    return self._status(state, "Memory settings changed; results were discarded.")
                if offset > len(card_text(card)):
                    raise ValueError("Offset exceeds card text length; read again from offset=0.")
                return self._payload_response(state, json.loads(self._card_page(card, offset)))
            except (ValueError, TypeError) as exc:
                return self._status(state, str(exc))
            except Exception:
                self.warn("personal_context", "个人卡片操作失败，请检查存储；不要重复盲目覆盖。")
                return self._status(state, "Personal card operation failed; read its revision before retrying a write.")

    async def _bot_card(self, cfg, scope, **kwargs):
        return await self._reference_card(cfg, scope, "bot", **kwargs)

    async def _group_card(self, cfg, scope, **kwargs):
        return await self._reference_card(cfg, scope, "group", **kwargs)

    async def _reference_card(self, cfg, scope, kind, **kwargs):
        section = kind + "_context"
        def allowed():
            current = self.settings()
            return bool(current and current.signature == cfg.signature and current.group_enabled(scope.group)
                        and current.get(section, "enabled") and self.profile_current(scope))
        return await self.db(kind + "_card", scope, time.time(), allowed=allowed, **kwargs)

    @staticmethod
    def _bot_card_page(card, offset=0, kind="bot"):
        body = {k: v for k, v in card.items() if k not in {"status", "content"}}
        body.update(content=card["content"][offset:], offset=offset,
                    total_text_characters=len(card["content"]), next_offset=None, omitted=False)
        return json.dumps({kind + "_context": body}, ensure_ascii=False, separators=(",", ":"))

    async def bot_context(self, state, **kwargs):
        return await self._reference_context(state, "bot", **kwargs)

    async def group_context(self, state, **kwargs):
        # Group identity comes only from the authorized event, never tool arguments.
        return await self._reference_context(state, "group", **kwargs)

    async def _reference_context(self, state, kind, update=False, expected_revision=0, content="", clear=False, offset=0):
        section = kind + "_context"
        label = "Bot" if kind == "bot" else "Group"
        if state is None:
            return self._unavailable()
        if not self.profile_current(state.scope):
            return self._status(state, "Memory profile changed; start a new request.")
        async with state.lock:
            cfg = self.current()
            if not cfg or cfg.signature != state.signature or not cfg.group_enabled(state.scope.group):
                return self._status(state, "Memory settings changed or conversation is disabled.")
            if not cfg.get(section, "enabled"):
                return self._status(state, f"{label} context is disabled.")
            if update:
                if not cfg.get(section, "updates_enabled"):
                    return self._status(state, f"{label}-card updates are disabled.")
            try:
                if update:
                    if type(expected_revision) is not int or expected_revision < 0 or type(clear) is not bool or not isinstance(content, str):
                        raise ValueError("Use the latest revision, a content string and a boolean clear flag.")
                    maximum = cfg.get(section, "max_characters")
                    if len(content) > maximum:
                        raise ValueError(f"{label} card has {len(content)} characters; maximum is {maximum}. Condense and retry.")
                    if (clear and content) or (not clear and not content):
                        raise ValueError(f"Use clear=true with empty content to clear the {kind} card; otherwise supply its complete new content.")
                    card = await self._reference_card(cfg, state.scope, kind, content=content, expected_revision=expected_revision)
                    payload = {k: card[k] for k in ("status", "bot_id", "revision", "characters")}
                    if kind == "group":
                        payload["group_id"] = state.scope.group
                    if card["status"] == "revision_conflict":
                        payload["instruction"] = "Read the latest card and merge before retrying."
                    elif kind == "group":
                        payload["instruction"] = CARD_REPLY
                    return self._payload_response(state, payload)
                if type(offset) is not int or offset < 0:
                    raise ValueError("Use a nonnegative character offset.")
                card = await self._reference_card(cfg, state.scope, kind)
                current = self.current()
                if not current or current.signature != state.signature or not self.profile_current(state.scope):
                    return self._status(state, "Memory settings changed; results were discarded.")
                if offset > len(card["content"]):
                    raise ValueError(f"Offset exceeds the {kind} card; read again from offset=0.")
                return self._payload_response(state, json.loads(self._bot_card_page(card, offset, kind)))
            except (ValueError, TypeError) as exc:
                return self._status(state, str(exc))
            except Exception:
                self.warn(section, "参考卡片操作失败，请检查存储；再次写入前先重新读取版本。")
                return self._status(state, f"{label}-card operation failed; read its revision before retrying.")

    async def _maintain(self):
        try:
            while not self.closed:
                try:
                    cfg = self.current()
                    if cfg and cfg.enabled:
                        days = cfg.get("storage", "retention_days")
                        if days and (time.monotonic() - self.last_purge >= 3600 or days != self.last_retention):
                            await self.db("purge", time.time() - days * 86400)
                            self.last_purge = time.monotonic()
                        self.last_retention = days
                        if self.last_receipt_purge is None or time.monotonic() - self.last_receipt_purge >= 3600:
                            await self.profile("purge_receipts", time.time() - RECEIPT_TTL)
                            self.last_receipt_purge = time.monotonic()
                        if cfg.get("personal_context", "enabled") and time.monotonic() - self.last_card_purge >= 3600:
                            await self.db("purge_cards", time.time(), cfg.get("personal_context", "draft_days"),
                                          cfg.get("personal_context", "retention_days"),
                                          allowed=lambda: self._cards_allowed(cfg))
                            self.last_card_purge = time.monotonic()
                        descriptor = self.descriptor(cfg)
                        if descriptor and time.monotonic() >= self.index_retry_at and (
                            self.index_task is None or self.index_task.done()
                        ):
                            self.index_task = asyncio.create_task(self._index(cfg, descriptor))
                except Exception:
                    self.warn("maintenance", "记忆存储维护失败，请检查数据目录权限和磁盘空间。")
                await asyncio.sleep(2)
        except asyncio.CancelledError:
            pass

    async def _index(self, cfg, descriptor):
        try:
            rows = await self.db(
                "pending", descriptor[0], cfg.get("basic", "group_ids"),
                cfg.get("semantic_search", "index_existing_history"),
            )
            for row in rows:
                current = self.current()
                if not current or current.signature != cfg.signature:
                    return
                live = self.descriptor(current)
                if not live or live[0] != descriptor[0]:
                    return
                try:
                    source = f"QQ {row['user_id']} in group {row['group_id']}, {row['name']}: {row['text']}"
                    vector = await self.embed(cfg, descriptor, source)
                    current = self.current()
                    if current and current.signature == cfg.signature:
                        live = self.descriptor(current)
                        if live and live[0] == descriptor[0]:
                            await self.db("put_vector", row["id"], descriptor[0], vector, _profile=row.get("_profile", ""))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self.index_retry_at = time.monotonic() + 60
                    self.warn("embedding_index", "语义索引暂时失败，已保存的消息仍可关键词检索，稍后重试。")
        except asyncio.CancelledError:
            pass
        except Exception:
            self.index_retry_at = time.monotonic() + 60
            self.warn("index_storage", "索引存储暂时失败，请检查数据目录和磁盘空间。")

    async def close(self):
        self.closed = True
        tasks = [t for t in (self.monitor, self.index_task, *self.remote_tasks) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(self.pool.shutdown, wait=True, cancel_futures=True)
