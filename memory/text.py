"""Conservative text budgeting and Chinese-aware lexical indexing."""

import copy
import json
import re
from datetime import datetime, timedelta, timezone
from .language import choose

MARKER = "[Context Manager archive v1]"
MEMORY_TOOLS = {"cm_search_memory", "cm_read_conversation", "cm_get_user_memory", "cm_get_personal_context", "cm_update_personal_context", "cm_get_bot_context", "cm_update_bot_context", "cm_get_group_context", "cm_update_group_context"}


def automatic_match(query, text):
    """Conservative lexical gate for unsolicited recall only; explicit tools stay broad."""
    stop = {"the", "and", "this", "that", "what", "you", "are", "was", "with", "have",
            "is", "it", "a", "an", "to", "of", "in", "on", "for", "do", "does",
            "今天", "今晚", "现在", "这个", "那个", "怎么", "什么", "觉得", "可以", "我们",
            "你们", "他们", "一起", "一下", "还有", "时候", "真的", "好玩", "玩吗", "你好", "哈哈"}
    # Single Han characters and generic chat words cannot trigger archive injection.
    wanted = {v for v in terms(query) if len(v) > 1 and v not in stop}
    matched = wanted.intersection(terms(text))
    return bool(matched) and (len(matched) >= 2 or any(len(v) >= 3 for v in matched) or query.strip().casefold() in matched)


def cost(value):
    """UTF-8 bytes plus framing: conservative allowance, not a model tokenizer."""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(value.encode("utf-8")) + 16


def clip(text, allowance):
    if allowance <= 16:
        return ""
    data = text.encode("utf-8")
    if len(data) + 16 <= allowance:
        return text
    suffix = "…"
    return data[: max(0, allowance - 16 - len(suffix.encode()))].decode("utf-8", "ignore") + suffix


def terms(text):
    """Latin words plus Chinese characters/bigrams; no FTS extension required."""
    found = set(re.findall(r"[a-z0-9_]+", text.casefold()))
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        found.update(run)
        found.update(run[i:i + 2] for i in range(len(run) - 1))
    return sorted(t for t in found if len(t) <= 128)


def plain(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def clean_history(history):
    """Remove our previous injected blocks; never mutate AstrBot's saved history."""
    result = []
    removed_calls = set()
    for source in history or []:
        if not isinstance(source, dict):
            continue
        msg = copy.deepcopy(source)
        if msg.get("tool_calls"):
            removed_calls.update(
                call.get("id") for call in msg["tool_calls"]
                if call.get("function", {}).get("name") in MEMORY_TOOLS
            )
            msg["tool_calls"] = [
                call for call in msg["tool_calls"] if call.get("id") not in removed_calls
            ]
            if not msg["tool_calls"]:
                msg.pop("tool_calls")
                if not msg.get("content"):
                    continue
        if msg.get("role") == "tool" and msg.get("tool_call_id") in removed_calls:
            continue
        content = msg.get("content")
        if isinstance(content, str) and content.startswith(MARKER):
            continue
        if isinstance(content, list):
            msg["content"] = [
                part for part in content
                if not (isinstance(part, dict) and part.get("text", "").startswith(MARKER))
            ]
        if (msg.get("role") in ("user", "assistant") and not msg.get("tool_calls")
                and not msg.get("function_call") and not msg.get("audio")):
            content = msg.get("content")
            if content is None or (isinstance(content, str) and not content.strip()):
                continue
            if isinstance(content, list) and all(
                isinstance(part, dict) and part.get("type") == "text" and not (part.get("text") or "").strip()
                for part in content
            ):
                continue
        result.append(msg)
    return result


def _history_blocks(history, bind_checkpoints):
    """Keep tool calls with their results and AstrBot checkpoints with their anchors."""
    blocks = []
    items = clean_history(history)
    i = 0
    while i < len(items):
        msg = items[i]
        calls = msg.get("tool_calls")
        if calls:
            ids = {c.get("id") for c in calls if c.get("id")}
            block = [msg]
            i += 1
            seen = set()
            while i < len(items) and items[i].get("role") == "tool":
                response = items[i]
                if response.get("tool_call_id") in ids:
                    block.append(response)
                    seen.add(response["tool_call_id"])
                i += 1
            if ids and seen == ids:
                blocks.append(block)
            continue
        if bind_checkpoints and msg.get("role") == "_checkpoint":
            if blocks and blocks[-1][-1] is items[i - 1]:
                blocks[-1].append(msg)
        elif msg.get("role") != "tool":
            blocks.append([msg])
        i += 1
    return blocks


def _block_cost(block):
    return sum(cost(message) for message in block)


def _batch_window(blocks, limit, reserve_percent):
    """Choose a complete suffix on overflow. Return None for an oversized turn."""
    # AstrBot prepends persona examples on each request without saving them.
    # Keep the examples together when the newest complete turn also fits.
    start = 0
    fixed = 0
    while start < len(blocks) and blocks[start][0].get("_no_save"):
        fixed += _block_cost(blocks[start])
        start += 1

    used = 0
    turns = []
    for index in range(len(blocks) - 1, start - 1, -1):
        used += _block_cost(blocks[index])
        if used > limit:
            break
        if blocks[index][0].get("role") == "user":
            turns.append((index, used))
    else:
        if used + fixed <= limit:
            # No reserve on ordinary turns, even if the window is exactly full.
            return [m for block in blocks for m in block], used + fixed

    if not turns:
        return None
    if fixed + turns[0][1] > limit:
        start = fixed = 0

    # Aim for the closest user boundary, keeping more context on a tie.
    target = limit * (100 - reserve_percent) // 100
    index, used = min(
        ((i, size) for i, size in turns if fixed + size <= limit),
        key=lambda item: (abs(fixed + item[1] - target), -item[1]),
    )
    kept = blocks[:start] + blocks[index:]
    return [m for block in kept for m in block], fixed + used


def trim_history(history, allowance, language="zh", reserve_percent=25):
    """Bound native history by framed UTF-8 bytes. Only create space on overflow."""
    blocks = _history_blocks(history, bind_checkpoints=reserve_percent > 0)
    if reserve_percent:
        window = _batch_window(blocks, allowance, reserve_percent)
        if window is not None:
            return window

    # A zero reserve uses the original tight window. Also use it when even the
    # newest turn cannot fit, so the soft target never forces an excerpt.
    selected = []
    used = 0
    for block in reversed(blocks):
        size = _block_cost(block)
        if used + size > allowance:
            if selected:
                break
            if not block[0].get("tool_calls"):
                tail = block[1:]  # attached checkpoints
                excerpt = history_excerpt(
                    block[0], allowance * 3 // 4 - _block_cost(tail), language
                )
                if excerpt is not None:
                    selected.append([excerpt, *tail])
                    used = cost(excerpt) + _block_cost(tail)
            continue
        selected.append(block)
        used += size
    return [m for block in reversed(selected) for m in block], used


def history_excerpt(message, allowance, language="zh"):
    content = message.get("content")
    if isinstance(content, list) and all(isinstance(p, dict) and p.get("type") == "text" for p in content):
        content = plain(content)
    if not isinstance(content, str) or message.get("role") not in {"user", "assistant"}:
        return None
    marker = choose(language, "\n[较长的前文保留了开头和结尾，中间已省略。]\n", "\n[Long earlier message: beginning and ending retained; middle omitted.]\n")
    base = copy.deepcopy(message)
    base["content"] = marker
    room = allowance - cost(base) - 40
    if room < 64:
        return None
    data = content.encode("utf-8")
    # Keep the setup and ending; decode only complete UTF-8 characters.
    half = room // 2
    base["content"] = data[:half].decode("utf-8", "ignore") + marker + data[-half:].decode("utf-8", "ignore")
    return base if cost(base) <= allowance else None


def public_message(row, text_allowance=1800, max_characters=None):
    offset = max(0, min(int(row.get("_offset", 0)), len(row["text"])))
    remaining = row["text"][offset:]
    if max_characters is None:
        shown = clip(remaining, text_allowance)
        consumed = len(shown) - (1 if cost(remaining) > text_allowance and shown else 0)
    else:
        # No inserted ellipsis: next_offset identifies an exact, lossless continuation.
        shown = remaining[:max_characters]
        consumed = len(shown)
    next_offset = offset + consumed
    return {
        "memory_id": row["id"], "group_id": row["group_id"],
        "user_id": row["user_id"], "name": clip(row["name"], 160),
        "role": row["role"], "record_kind": row.get("record_kind", "legacy"),
        **({"time_local": row["local_time"]} if row.get("local_time") else
           {"time_utc": datetime.fromtimestamp(row["ts"], timezone.utc).isoformat()}),
        "reply_to": row["reply_to"],
        "text": shown, "text_offset": offset, "text_total_chars": len(row["text"]),
        "next_offset": next_offset if next_offset < len(row["text"]) else None,
    }


def locate_matches(rows, query):
    """Expose evidence near a lexical match, including matches deep in long messages."""
    candidates = sorted(terms(query), key=lambda t: (-len(t), t))
    for row in rows:
        lowered = row["text"].lower()
        position = lowered.find(query.lower()) if query.strip() else -1
        if position < 0:
            position = next((lowered.find(t) for t in candidates if t in lowered), 0)
        row["_offset"] = max(0, position - 80)
    return rows


def pack(rows, allowance, seen=None, metadata=None, measure=cost):
    """Return valid JSON, dropping/clipping entries instead of cutting JSON text."""
    seen = set() if seen is None else seen
    metadata = metadata or {}
    entries, ids = [], []
    for row in rows:
        if row["id"] in seen:
            continue
        remaining = allowance - measure({"messages": entries, **metadata}) - 32
        if remaining < 220:
            break
        entry = public_message(row, min(1800, max(32, remaining - 350)))
        proposed = {"messages": entries + [entry], **metadata}
        if measure(proposed) <= allowance:
            entries.append(entry)
            ids.append(row["id"])
    output = json.dumps({"messages": entries, **metadata}, ensure_ascii=False, separators=(",", ":"))
    if measure({"messages": entries, **metadata}) > allowance:
        return "", []
    return output, ids


def date_bound(value, end=False):
    """Offset-free dates use OS local time, including DST for each boundary."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if end and len(value) == 10:
        parsed += timedelta(days=1)
    return parsed.timestamp()


def local_time(stamp):
    """Format an instant in the host timezone with that instant's UTC offset."""
    return datetime.fromtimestamp(stamp, timezone.utc).astimezone().isoformat()
