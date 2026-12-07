"""Bounded global user cards; no group-based access or extra model calls."""

import json

from .text import local_time

SECTIONS = ("confirmed", "current_work", "tentative")


def validate_content(confirmed, current_work, tentative, maximum):
    values = dict(zip(SECTIONS, (confirmed, current_work, tentative)))
    if any(not isinstance(v, str) for v in values.values()):
        raise ValueError("All card sections must be strings.")
    size = sum(len(v) for v in values.values())
    if size > maximum:
        raise ValueError(f"Card has {size} characters; maximum is {maximum}. Condense the complete card and retry.")
    return values


def expire(content, updated_at, now, draft_days, retention_days):
    if updated_at and now - updated_at >= retention_days * 86400:
        return {}
    result = dict(content)
    draft = result.get("tentative")
    if draft:
        lines = draft.get("draft_lines", [{"text": draft["text"], "updated_at": draft["updated_at"]}])
        live = [line for line in lines if now - line["updated_at"] < draft_days * 86400]
        if not live or not "\n".join(line["text"] for line in live):
            result.pop("tentative")
        elif live != lines:
            result["tentative"] = {**draft, "text": "\n".join(line["text"] for line in live), "draft_lines": live}
    return result


def public_card(user, revision, content):
    sections = {key: content[key]["text"] for key in SECTIONS if key in content}
    return {
        "user_id": user, "revision": revision,
        "sections": sections, "characters": sum(len(v) for v in sections.values()),
        "sources": {key: {"source_group_id": entry["source_group_id"],
                           "updated_local": local_time(entry["updated_at"])}
                    for key, entry in content.items()},
    }


def card_text(card):
    return "\n\n".join(key + ":\n" + value for key, value in card["sections"].items())


def transact(store, scope, user, now, draft_days, retention_days,
             values=None, expected_revision=None, allowed=None):
    """Serialize expiry, revision check and replacement across connections/processes.

    Empty revision tombstones prevent stale writers recreating a cleared/expired
    card. They contain no personal text or source metadata and no revision history.
    """
    key = [scope.platform, scope.bot, user]
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if allowed is not None and not allowed():
            raise ValueError("Memory settings changed; card operation was cancelled.")
        row = db.execute("SELECT * FROM personal_cards WHERE platform=? AND bot=? AND user_id=?", key).fetchone()
        revision = row["revision"] if row else 0
        content = json.loads(row["content"]) if row else {}
        updated = row["updated_at"] if row else 0
        live = expire(content, updated, now, draft_days, retention_days)
        expired = live != content
        if expired:
            revision += 1
            db.execute("UPDATE personal_cards SET revision=?,content=? WHERE platform=? AND bot=? AND user_id=?",
                       [revision, json.dumps(live, ensure_ascii=False)] + key)
        status = "ok"
        if values is not None:
            if revision != expected_revision:
                status = "revision_conflict"
            else:
                replacement = {}
                for section in SECTIONS:
                    text = values.get(section, "")
                    if text:
                        old = live.get(section)
                        replacement[section] = old if old and old["text"] == text else {
                            "text": text, "updated_at": now, "source_group_id": scope.group,
                        }
                        if section == "tentative" and replacement[section] is not old:
                            old_times = {line["text"]: line["updated_at"] for line in (old or {}).get("draft_lines", [])}
                            replacement[section]["draft_lines"] = [
                                {"text": line, "updated_at": old_times.get(line, now)} for line in text.split("\n")
                            ]
                if replacement != live:
                    revision += 1
                    updated = now
                    live = replacement
                    db.execute("INSERT INTO personal_cards VALUES(?,?,?,?,?,?) "
                               "ON CONFLICT(platform,bot,user_id) DO UPDATE SET "
                               "revision=excluded.revision,updated_at=excluded.updated_at,content=excluded.content",
                               key + [revision, updated, json.dumps(live, ensure_ascii=False)])
                else:
                    status = "unchanged"
        if allowed is not None and not allowed():
            # Roll back expiry and writes if settings changed while acquiring or
            # using the database transaction, including queued operations.
            raise ValueError("Memory settings changed; card operation was cancelled.")
        return {"status": status, **public_card(user, revision, live)}
