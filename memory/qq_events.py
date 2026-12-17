"""OneBot group events. Only selected public fields belong in the chat archive."""

import re
from collections.abc import Mapping


def qq_id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    value = str(value).strip()
    return value if value.isascii() and value.isdecimal() and value.strip("0") else ""


def message_id(value):
    """OneBot message IDs can be signed, unlike QQ account numbers."""
    if isinstance(value, (int, str)) and re.fullmatch(r"-?[0-9]{1,20}", str(value)):
        return str(int(value))
    return ""


def raw_event(event):
    raw = getattr(event.message_obj, "raw_message", None)
    return raw if isinstance(raw, Mapping) else {}


def short(value):
    return " ".join(str(value or "").split())[:128]


def segment_labels(raw):
    segments = raw.get("message")
    if not isinstance(segments, list):
        return ""
    labels = []
    for segment in segments:
        if not isinstance(segment, Mapping):
            continue
        kind = short(segment.get("type"))
        if kind == "text":
            data = segment.get("data")
            if isinstance(data, Mapping) and isinstance(data.get("text"), str):
                labels.append(data["text"])
        elif kind:
            labels.append(f"[{kind}]")
    return " ".join(labels).strip()


NOTICE_NAMES = {
    ("group_increase", "invite"): "Joined by invitation / 受邀入群",
    ("group_increase", "approve"): "Joined after approval / 获准入群",
    ("group_decrease", "leave"): "Left group / 主动退群",
    ("group_decrease", "kick"): "Removed from group / 被移出群聊",
    ("group_decrease", "kick_me"): "Bot removed from group / 机器人被移出群聊",
    ("group_admin", "set"): "Made group admin / 成为群管理员",
    ("group_admin", "unset"): "Group admin removed / 取消群管理员",
    ("group_ban", "ban"): "Muted / 禁言",
    ("group_ban", "lift_ban"): "Unmuted / 解除禁言",
    ("notify", "honor"): "Group honor / 群荣誉变更",
    ("notify", "lucky_king"): "Lucky red packet / 红包运气王",
    ("group", "add"): "Join request / 申请入群",
    ("group", "invite"): "Group invitation / 邀请入群",
}
NOTICE_TYPES = {
    "group_recall": "Message recalled / 消息撤回",
    "group_increase": "Joined group / 入群",
    "group_decrease": "Member left / 群成员减少",
    "group_upload": "File uploaded / 上传群文件",
    "group_card": "Group nickname changed / 群名片变更",
    "group_msg_emoji_like": "Message reaction / 消息表情回应",
    "essence": "Group highlight / 群精华变更",
}


def describe_notice(raw, user):
    """Describe the subject and operator separately, including moderator recalls."""
    post = raw.get("post_type")
    if post not in ("notice", "request") or raw.get("sub_type") == "poke":
        return ""
    kind = short(raw.get(post + "_type"))
    sub = short(raw.get("sub_type"))
    label = NOTICE_NAMES.get((kind, sub)) or NOTICE_TYPES.get(kind, "Group event / 群事件")
    fields = [f"{post}={kind or 'unknown'}"]
    if sub:
        fields.append(f"sub_type={sub}")
    if kind == "group_ban" and str(raw.get("user_id")) == "0":
        fields.append("target=all_members")
    else:
        field = "author_qq" if kind == "group_recall" else "member_qq"
        fields.append(f"{field}={user or 'unknown'}")
    for key, name in (("operator_id", "operator_qq"), ("target_id", "target_qq"), ("sender_id", "sender_qq")):
        value = qq_id(raw.get(key))
        if value:
            fields.append(f"{name}={value}")
    mid = message_id(raw.get("message_id"))
    if mid:
        fields.append(f"qq_message_id={mid}")
    if kind == "group_ban" and str(raw.get("duration")).isdecimal():
        fields.append(f"duration_seconds={raw['duration']}")
    if kind == "group_upload" and isinstance(raw.get("file"), Mapping):
        fields.append("file=" + short(raw["file"].get("name")))
    if kind == "group_card":
        fields.extend(["old=" + short(raw.get("card_old")), "new=" + short(raw.get("card_new"))])
    if sub == "honor":
        fields.append("honor=" + short(raw.get("honor_type")))
    return f"[{label}: " + "; ".join(fields) + "]"
