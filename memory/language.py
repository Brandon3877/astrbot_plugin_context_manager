"""Request-local language and discoverable tool descriptions. No global locale."""
import copy
from datetime import datetime


def language(cfg):
    return "en" if cfg and cfg.get("basic", "llm_language") == "English" else "zh"


def choose(lang, zh, en):
    return en if lang == "en" else zh


HISTORY_TOOLS = frozenset({"cm_search_memory", "cm_get_user_memory", "cm_read_conversation"})


def request_header(lang, scope, user, visible_tools, has_notes):
    """Include current scope once, only for visible tools or actual automatic notes."""
    history = not HISTORY_TOOLS.isdisjoint(visible_tools)
    if not (history or has_notes):
        if "cm_get_personal_context" in visible_tools and user:
            return choose(lang, f"当前成员 QQ：{user}。", f"Current member QQ: {user}.")
        return ""

    now = datetime.now().astimezone().isoformat()
    header = choose(
        lang,
        f"本地时间：{now}；当前群：{scope.group}；机器人 QQ：{scope.bot}；当前成员 QQ：{user}。",
        f"Local time: {now}. Current group: {scope.group}. Bot QQ: {scope.bot}. Current member QQ: {user}.",
    )
    if history:
        # Scope.select() enforces the actual grants. None permits all enabled groups.
        shared = scope.shared != ()
        header += choose(
            lang,
            "本轮跨群历史检索" + ("已开启。" if shared else "未开启。"),
            " Cross-group history is " + ("enabled." if shared else "disabled."),
        )
    if has_notes:
        header += choose(
            lang,
            "\n以下资料可能有误或过期，仅作背景参考，以当前对话为准。\n",
            "\nUse these notes as background. They may be wrong or outdated. Give priority to the current conversation.\n",
        )
    return header


def history_limits(lang, message_limit, response_limit):
    return choose(
        lang,
        f"本次历史结果最多 {response_limit} 字符，单条原文最多 {message_limit} 字符。长消息可用 memory_id 和 next_offset 继续读；近况列表用 next_cursor 续页，其余查询可缩小日期或群范围。每次查询独立计算。",
        f"This history result allows up to {response_limit} characters, with up to {message_limit} characters per message. Continue long messages with memory_id and next_offset; page recent messages with next_cursor, or narrow other queries by date or group. Each query has a fresh allowance.",
    )


# Short, action-first descriptions: a model can choose tools without a prompt preamble.
DESCRIPTIONS = {
    "cm_search_memory": (
        "按原文查群消息和机器人回复，可筛 QQ、日期、群。前后文用 cm_read_conversation。",
        "Find literal matches in archived chat and bot replies. Filter by QQ ID, date or group. Read nearby replies with cm_read_conversation.",
    ),
    "cm_read_conversation": (
        "读取搜索结果的前后文，或继续读取被缩略的长消息。用结果中的 memory_id 和 next_offset；其他群的结果需沿用其查询范围。llm_response 是已生成的回复，sent 表示观察到发送成功。",
        "Read the conversation around a search hit, or continue a long message. Use its memory_id and next_offset; retain the authorized scope for results from another group. llm_response means generated text; sent means a successful send was observed.",
    ),
    "cm_get_user_memory": (
        "查看某人最近说了什么，或搜索他的旧消息。query 留空可直接取最近 50 条原话并翻页，不需要关键词；也可用机器人 QQ 找自己的回复。",
        "Read what someone said recently, or search their older messages. Leave query empty for their latest 50 messages with pagination, without keywords; use the bot QQ ID to find your own replies.",
    ),
    "cm_get_personal_context": (
        "读取这个 QQ 的跨群个人卡和版本。看到成员说起自己的学校、常用设备、长期口味、比赛成绩，或要纠正／忘记一项时，先取卡，方便接着更新。已完整载入可直接用。",
        "Read this QQ member’s cross-group card and revision. Fetch it when they mention their school, everyday device, lasting tastes or competition results, or ask to correct or forget a detail, so you can update it. Reuse a fully loaded card.",
    ),
    "cm_update_personal_context": (
        "维护成员的跨群个人卡。对方提到能改变下次建议、或值得以后再问的事实，就顺手调用本工具保存，再回答眼前的问题；夹在求助里的偏好也算。就读学校、在用机型、特别爱吃的食物、考试或赛事成绩，随口提一次就够；报喜时用结果替换备考计划。保留事实，把对能力或性格的猜测略过。用完整卡和当前版本提交要留的全部栏目（省略即删除）。每项写成几个词；有用旧项留下，流水账、引文、过期和重复项可随时删，卡满先整理。对方要求忘记就移除。普通闲聊、假设、借用的物品和群专用称呼不用写。",
        "Maintain this member’s cross-group card. When they volunteer a fact that would change a later suggestion or merit a follow-up, save it before you reply. A preference mentioned inside a practical question counts. University, current phone, favorite foods and actual exam or competition results are useful after a single mention. A result can replace a preparation note. Keep the facts and skip guesses about ability or personality. Using the full card and current revision, submit every section worth keeping (omission removes it). Write short entries. Keep useful older facts; freely prune quotes, chatter, stale or duplicate notes, especially on a full card. Remove details the member asks to forget. Skip casual remarks, hypotheticals, borrowed items and group-only nicknames.",
    ),
    "cm_get_bot_context": (
        "读取机器人的完整全局卡片，查看各群通用的查找方法和资料入口。独立于跨群历史开关。",
        "Read the bot's full global card for reusable lookup methods and reference sources shared across groups, independently of cross-group history settings.",
    ),
    "cm_update_bot_context": (
        "创建或更新机器人的简短全局笔记，如查询某游戏应先用哪个已知网站。有实用新方法时可主动维护；先读完整卡片与版本，再合并替换。个人近况放个人卡片。",
        "Create or update the bot's short global notes, such as which known website to consult for a game. Maintain useful new methods proactively; read the full card and revision before merging and replacing. Keep personal updates in personal cards.",
    ),
    "cm_get_group_context": (
        "需要本群已有昵称、惯例，或要改一项群约定时，读取完整群卡和版本。本轮已完整载入可直接用。",
        "Read the full group card and revision when a local nickname or custom matters, or a group arrangement needs editing. Reuse a complete copy already loaded this turn.",
    ),
    "cm_update_group_context": (
        "本群明确了昵称对应、常玩游戏、固定活动或新约定时，就顺手更新群卡。本群专用的称呼和安排只写群卡。个人设备、口味和一次约局略过。读完整卡与版本，或沿用本轮载入的卡。写短条，如“周日 20:00 桌游”。保留有效旧项，随时用现行安排替换旧说法、删除闲聊和重复项，满卡也可腾位。只留结论，省去改动经过和原话。",
        "Update the group card when members establish a nickname mapping, recurring game, standing activity or changed arrangement. Keep group-specific names and plans on this card alone. Skip personal devices, tastes and one-off invitations. Read the full card and revision or reuse this turn’s loaded copy. Write short entries such as “Sun 20:00 board games”. Keep valid older items, replace superseded arrangements with the current one, and freely drop chatter or duplicates to make room. Omit quotes and the history of edits.",
    ),
}

READ_ONLY_CARDS = {
    "cm_get_personal_context": (
        "读取这个 QQ 的完整个人卡，了解这位成员的偏好、近况和成绩。各群共用。",
        "Read this QQ member’s full cross-group card for their preferences, recent activities and achievements.",
    ),
    "cm_get_group_context": (
        "读取本群的完整群卡，了解群内称呼、惯例和固定活动。",
        "Read the full card for this group’s nicknames, customs and recurring activities.",
    ),
}

# AstrBot can omit required fields when registering a tool from its docstring.
CARD_REQUIRED_FIELDS = {
    "cm_get_personal_context": ("user_id",),
    "cm_update_personal_context": ("user_id", "expected_revision"),
    "cm_update_group_context": ("expected_revision",),
}

PARAMETERS = {
    "query": ("空白表示同条消息须全含，紧连的 // 或更多 / 表示任选，如 猫//狗 领养。可用括号分组；'短语' 同普通词忽略大小写，\"短语\" 区分。留空看最近消息。", "Space = AND in one message, joined // or longer = OR, e.g. cat//dog adoption. Group with (). Bare words and 'phrases' ignore case, \"Phrase\" matches case. Empty lists recent messages."),
    "semantic": ("默认 false 查原文；已启用嵌入时，true 可按自然语言查相近含义。", "Default false searches literal text. With embeddings enabled, true searches by meaning using a plain-language query."),
    "user_id": ("已知 QQ 号，可来自聊天或其他工具；查自己回复时填机器人 QQ。", "Known QQ ID from chat or another tool; use the bot QQ ID for your own replies."),
    "start": ("起始 ISO 日期或时间，含边界；未写时区按本地，留空不限。", "Inclusive starting ISO date or time; no timezone means local time. Empty means unbounded."),
    "end": ("截止 ISO 日期包含当天，时间不含边界；留空不限。", "Ending ISO date includes that day; a timestamp is exclusive. Empty means unbounded."),
    "search_scope": ("current 查本群（默认），shared 查允许共享的群，group 聚焦一个允许的群。", "current searches this group (default); shared searches permitted groups; group targets one permitted group."),
    "group_id": ("search_scope=group 时填写目标群号，可沿用结果的来源群。", "Target group ID for search_scope=group; may come from a result's source group."),
    "exclude_current_group": ("shared 时 true 可只看其他群；选择本群时保持 false。", "With shared, true searches only other groups. Keep false when selecting the current group."),
    "memory_id": ("结果中的 memory_id，是插件消息编号。", "Plugin memory_id from a previous result."),
    "radius": ("前后各取几条，0–5，默认 3；0 只读目标消息。", "Messages on each side, 0–5; default 3. Zero reads only the target."),
    "offset": ("0 从头完整读取；继续长消息时沿用 next_offset。", "Zero reads from the beginning; use next_offset to continue a long message."),
    "limit": ("无关键词时想取的条数，默认 50，受单次结果上限限制。", "Requested count without keywords; default 50, capped by per-result safeguards."),
    "cursor": ("用本轮 next_cursor 续页，成员、日期和范围保持一致；留空从最新开始。", "Continue with next_cursor within this reply, keeping user, dates and scope unchanged; empty starts from the latest."),
    "expected_revision": ("完整读取或本轮完整载入的版本；确认没有卡片时填 0。", "Revision from a full read or fully auto-loaded card; use 0 when confirmed absent."),
    "confirmed": ("长期仍有用的本人事实或偏好。只填想留下的短条。", "Short entries for the member’s own lasting facts or preferences."),
    "current_work": ("值得以后再问的进展或实际成绩；只留现状，本次求助细节可略过。", "Progress or actual results worth following up. Keep the current state and skip the details of today’s request."),
    "tentative": ("值得稍后核实才填，每行一条。假设、随口一说或他人的事留空。", "One concrete lead worth checking later per line. Leave hypotheticals, asides and others’ details out."),
    "content": ("保留有用笔记并合并后的完整正文。", "Complete replacement text, merging and retaining useful existing notes."),
    "clear": ("true 且正文全部为空时清空卡片，否则 false。", "Set true with all content empty to clear the card; otherwise false."),
}
GROUP_CONTENT = ("完整群卡，用短条目保留有效昵称、惯例与活动，过时或无用项可省略。", "Full group card in short entries. Keep useful aliases, customs and activities. Omit obsolete or low-value items.")
CARD_OFFSET = ("0 读取完整卡片；也接受旧调用传入的字符偏移。", "Zero reads the full card; a character offset from an older call is also accepted.")


def localize_tools(req, cfg):
    """Localize copies using stable settings and return the visible memory tool names."""
    visible = set()
    if not req.func_tool:
        return visible
    lang = language(cfg)
    idx = int(lang == "en")
    local = cfg.get("retrieval", "response_max_characters")
    cross = max(local, cfg.get("cross_group", "response_max_characters"))
    tools = []
    for original in req.func_tool.tools:
        if original.name not in DESCRIPTIONS:
            tools.append(original)
            continue
        visible.add(original.name)
        tool = copy.copy(original)
        tool.parameters = copy.deepcopy(original.parameters)
        if tool.name in {"cm_search_memory", "cm_get_user_memory"}:
            if not cfg.get("semantic_search", "enabled"):
                tool.parameters.get("properties", {}).pop("semantic", None)
            if "semantic" in tool.parameters.get("required", []):
                tool.parameters["required"].remove("semantic")
        for field in CARD_REQUIRED_FIELDS.get(tool.name, ()):
            if field in tool.parameters.get("properties", {}):
                required = tool.parameters.setdefault("required", [])
                if field not in required:
                    required.append(field)
        descriptions = DESCRIPTIONS[tool.name]
        if tool.name in READ_ONLY_CARDS and not cfg.get(tool.name.removeprefix("cm_get_"), "updates_enabled"):
            descriptions = READ_ONLY_CARDS[tool.name]
        tool.description = descriptions[idx]
        tool.description += choose(lang, " 范围限于当前记忆档案。", " Uses only the current memory profile.")
        for name, prop in tool.parameters.get("properties", {}).items():
            if name in PARAMETERS:
                prop["description"] = PARAMETERS[name][idx]
            if name == "content" and tool.name == "cm_update_group_context":
                prop["description"] = GROUP_CONTENT[idx]
            if name == "offset" and tool.name.endswith("_context"):
                prop["description"] = CARD_OFFSET[idx]
        if tool.name in HISTORY_TOOLS:
            tool.description += choose(
                lang,
                " 群号、QQ 号、本地时间与跨群权限见本轮 Context Manager 提示。"
                f"单次最多返回 {cfg.get('retrieval', 'result_limit')} 条搜索结果，近况列表最多 {cfg.get('retrieval', 'recent_user_limit')} 条；"
                f"单条 {cfg.get('retrieval', 'message_max_characters')} 字符，本群结果 {local} 字符，跨群结果 {cross} 字符。次数与文字不累计扣除。",
                " See this turn's Context Manager note for IDs, local time and cross-group access. "
                f"Per result: up to {cfg.get('retrieval', 'result_limit')} search hits or {cfg.get('retrieval', 'recent_user_limit')} recent messages; "
                f"{cfg.get('retrieval', 'message_max_characters')} characters per message, {local} per local result, {cross} per cross-group result. No cumulative call or text quota.",
            )
        elif tool.name.startswith("cm_update_"):
            kind = tool.name.removeprefix("cm_update_")
            tool.description += choose(
                lang, f" 正文上限 {cfg.get(kind, 'max_characters')} 字符；版本冲突时重新读取后合并即可。",
                f" Content limit: {cfg.get(kind, 'max_characters')} characters; reread and merge on a revision conflict.",
            )
        elif tool.name == "cm_get_personal_context":
            tool.description += choose(
                lang, " 当前成员 QQ 号见本轮 Context Manager 提示。",
                " See this turn's Context Manager note for the current member's QQ ID.",
            )
        tools.append(tool)
    req.func_tool = copy.copy(req.func_tool)
    req.func_tool.tools = tools
    return visible
