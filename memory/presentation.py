"""Bilingual model-facing notices; archive content and technical keys stay intact."""
import json
import re

from .text import cost
from .language import choose


CARD_REPLY = "Reply to the conversation. Mention the card edit only if the member asked about it."

NOTICES = {
    CARD_REPLY: "接着回应对方刚说的事；对方问起记忆时，再提卡片的改动。",
    "Check the groups and quotes. Use spaces for AND and a//b for OR.": "请检查括号和引号是否成对。用空格表示同时包含，用 a//b 表示任选。",
    "Use up to 32 nested groups.": "请把括号嵌套控制在 32 层以内。",
    "Shorten the query to 2000 characters.": "请将查询缩短到 2000 字符以内。",
    "Use text for query and a boolean for semantic.": "query 请填写文字，semantic 请填 true 或 false。",
    "Semantic lookup needs an enabled embedding provider and a nonempty query.": "按含义查询需要已启用的嵌入提供商及非空查询，也可用关键词查原文。",
    "Semantic lookup is unavailable. Try a keyword query.": "语义查询暂时不可用，可用关键词查原文。",
    "Memory profile changed; start a new request.": "记忆档案已切换，这轮先按已有信息聊；下一轮会使用新档案。",
    "No recall context is available for this request.": "这轮暂时没有可用的记忆上下文，可以先接着聊。",
    "Memory is disabled for this conversation.": "当前会话未开启记忆功能。",
    "Memory settings changed or tools are disabled.": "设置已更新，或本轮没有开启检索工具。",
    "Use a numeric QQ user ID string; never invent an ID.": "QQ 号请用纯数字文本填写。",
    "Use a known numeric QQ ID string; never invent an ID.": "QQ 号请用已知的纯数字文本填写。",
    "The start date must be earlier than the end date.": "起始日期需早于截止日期，可以调整后再查。",
    "Use an integer memory ID, radius 0–5, and a nonnegative character offset.": "消息编号填整数，前后条数为 0–5，读取位置从 0 开始。",
    "A QQ user ID is required.": "这次查询需要填写成员的 QQ 号。",
    "Unknown memory action.": "这个记忆操作暂不支持。",
    "Pagination is only available for user lookup with an empty query.": "连续翻页适用于不填关键词的成员近况查询。",
    "Use a positive integer limit and a cursor string.": "条数填正整数，翻页标记沿用上次返回的文本即可。",
    "Invalid cursor: keep the same user, dates and scope within this reply.": "翻页标记暂不可用，请在本轮保持成员、日期和范围一致，或从最新一页重新查。",
    "Use valid ISO dates, QQ IDs and numeric memory IDs.": "可以检查一下日期格式、QQ 号和消息编号，再试一次。",
    "Memory lookup failed; do not invent missing evidence.": "这次查询暂未完成，先按已有信息聊，之后再试也可以。",
    "Memory settings changed; results were discarded.": "设置已更新，这次未提供旧设置下的结果。",
    "Memory settings changed or conversation is disabled.": "设置已更新，或当前会话未开启记忆。",
    "Global personal context is disabled.": "个人卡片未开启。",
    "Personal context updates are disabled.": "个人卡片当前可以读取，暂未开启更新。",
    "Use a nonnegative character offset.": "读取位置请用从 0 开始的整数。",
    "Use the revision from the latest card read and a boolean clear flag.": "版本号沿用最近读到的卡片，clear 填 true 或 false。",
    "To clear a global card, use clear=true with all sections empty.": "清空时将 clear 设为 true，并留空全部正文部分。",
    "Use clear=true to explicitly clear the global card in all groups.": "如果是要清空各群共用的个人卡片，可将 clear 设为 true。",
    "Read the current card, merge relevant changes, and retry with its revision.": "卡片刚有更新，读一下最新内容，再合并并沿用新版本即可。",
    "Read the latest card and merge before retrying.": "卡片刚有更新，读一下最新内容再合并即可。",
    "Offset exceeds card text length; read again from offset=0.": "读取位置已超过正文，可以从 offset=0 重新读。",
    "Personal card operation failed; read its revision before retrying a write.": "个人卡片操作暂未完成，再写之前读一下当前版本即可。",
    "Use the latest revision, a content string and a boolean clear flag.": "请沿用最新版本号，正文填文本，clear 填 true 或 false。",
    "All card sections must be strings.": "卡片各部分请填写文本。",
    "Memory settings changed; card operation was cancelled.": "设置已更新，这次没有修改个人卡片。",
    "Memory settings changed; reference card operation was cancelled.": "设置已更新，这次没有修改卡片。",
    "search_scope must be current, shared, or group.": "查询范围可选 current、shared 或 group。",
    "group_id must be a QQ group ID string.": "群号请用文本填写。",
    "exclude_current_group must be boolean.": "排除本群选项填 true 或 false。",
    "Cannot exclude the current group while selecting it.": "这次选择了本群，可把排除本群选项改为 false。",
    "Use search_scope=group with group_id.": "填写群号时，查询范围选 group 即可。",
    "Use a numeric group_id with search_scope=group.": "指定群查询时，请填写纯数字群号。",
    "Cross-group recall is not permitted for this request.": "本轮未开启跨群历史查询，可以先查本群。",
    "The requested group is outside the permitted sharing scope.": "这个群不在已开启的共享范围内，可以换一个允许的群。",
}
for kind, label, title in (("bot", "Bot", "LLM 全局卡片"), ("group", "Group", "群卡片")):
    NOTICES.update({
        f"{label} context is disabled.": f"{title}未开启。",
        f"{label}-card updates are disabled.": f"{title}当前可以读取，暂未开启更新。",
        f"Use clear=true with empty content to clear the {kind} card; otherwise supply its complete new content.": f"清空{title}时用 clear=true 并留空正文；更新时填写合并后的完整正文。",
        f"Offset exceeds the {kind} card; read again from offset=0.": "读取位置已超过正文，可以从 offset=0 重新读。",
        f"{label}-card operation failed; read its revision before retrying.": f"{title}操作暂未完成，再写之前读一下当前版本即可。",
    })


ENGLISH = {
    "No recall context is available for this request.": "Memory context is unavailable for this request; continue with what is available.",
    "Use a numeric QQ user ID string; never invent an ID.": "Please use a numeric QQ ID string.",
    "Use a known numeric QQ ID string; never invent an ID.": "Please use a known numeric QQ ID string.",
    "Memory lookup failed; do not invent missing evidence.": "The lookup did not complete. You can try again later and continue with the information available.",
}


def notice(text, language="zh"):
    if text in NOTICES:
        return ENGLISH.get(text, text) if language == "en" else NOTICES[text]
    match = re.fullmatch(r"(?:Card|Bot card|Group card) has (\d+) characters; maximum is (\d+)\..*", text)
    if match and not text.startswith("Bot card"):
        return choose(language, f"正文有 {match[1]} 字符，上限 {match[2]}。保留有用事实和现状，删去旧说法、重复和证据句，用短条重写整卡即可。",
                      f"The card has {match[1]} characters, limit {match[2]}. Keep useful facts and current arrangements. Drop stale items, repetition and evidence sentences, then retry the full card in short entries.")
    if match:
        return choose(language, f"正文有 {match[1]} 字符，上限 {match[2]}；精简后再写即可。",
                      f"The card has {match[1]} characters; the limit is {match[2]}. Condense it and try again.")
    # Unexpected exceptions are not useful model instructions or safe diagnostics.
    return choose(language, "这次操作暂未完成，可以检查参数或稍后再试。", "The operation did not complete. Check the parameters or try again later.")


def render_result(payload, language="zh"):
    body = {key: value for key, value in payload.items() if key not in {"usage", "limits"}}
    if "status" in body and body["status"] not in {"ok", "unchanged", "revision_conflict"}:
        body["status"] = notice(body["status"], language)
    if "instruction" in body:
        body["instruction"] = notice(body["instruction"], language)
    parts = [json.dumps(body, ensure_ascii=False, separators=(",", ":"))] if body else []
    if "limits" in payload:
        parts.append(payload["limits"])
    return "\n\n".join(parts)


def result_cost(payload, language="zh"):
    return cost(render_result(payload, language))
