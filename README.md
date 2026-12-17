# Context Manager for AstrBot

[简体中文](README_zh.md) · [Setup and dependencies](DEPENDENCIES_eng.md) · [WebUI reference (中文)](CONFIGURATION_zh.md) · [Changelog](CHANGELOG.md)

**v1.13.1** · 蓝皮机Golem & ChatGPT · QQ groups via aiocqhttp

Context Manager keeps a searchable archive of group conversations. The bot can look up an old answer, check what a member said recently, or follow a topic across several messages while keeping its everyday conversation window short.

## Quick start

You’ll need AstrBot 4.13.2 or later in the 4.x series, the built-in agent, Python 3.10+ with SQLite, and a working aiocqhttp connection. Keyword search needs no extra packages or embedding service.

> **Before you enable the plugin**  
> An empty **启用的群号** list includes **every QQ group** connected to this bot. By default, the plugin keeps archived messages indefinitely. Decide which groups to include, choose a retention period, and let members know what the bot will save.

1. Back up AstrBot data and configuration before upgrading. Install the ZIP from AstrBot’s plugin manager if it offers ZIP upload. For manual installation, stop AstrBot, extract the ZIP into `AstrBot/data/plugins/`, then start AstrBot. The full path should be `AstrBot/data/plugins/astrbot_plugin_context_manager/main.py`.
2. Open **上下文管理 Context Manager** in the WebUI. Under **基础设置 → 启用的群号**, enter one group number per entry. Under **历史保存 → 历史保留天数**, choose how long to keep group history. A value of `0` keeps it indefinitely.
3. For English tool descriptions and context labels, choose **基础设置 → 与模型沟通的语言 → English**. The default is Simplified Chinese. This setting leaves the WebUI, message and card text, and the bot’s reply language unchanged.
4. Save the settings and reload the plugin if prompted. The default setup lets a tool-capable model search on demand. The archive starts with events the plugin receives while enabled. It cannot fetch earlier QQ conversations.

Once the group has discussed a plan, try asking the bot *“What time did we agree to meet? Can you check the earlier messages?”* For an exact quote, ask it to read the surrounding messages as well.

> **Back up before changing AstrBot’s group chat memory enhancement.** Keeping it enabled can supply the same messages twice. Switching it off or back on may reset AstrBot’s own LLM conversation history. The plugin stores its archive separately and cannot restore a reset AstrBot conversation.

## Choose what the bot sees

| Goal | WebUI setting |
| --- | --- |
| Let the model decide when to look back | Keep **历史检索 → 允许聊天模型主动查找历史** on. Automatic additions can stay off. |
| Include group chatter since the previous exchange | Enable **近期会话窗口 → 自动补充近期群聊**. Messages that arrive while the bot is answering are eligible next time. |
| Suggest older messages before a reply | Enable **历史检索 → 回复前自动检索相关记忆** for a small selection from the current group. |
| Find similar meanings across different wording | Configure an [embedding provider](DEPENDENCIES_eng.md) and enable **语义搜索（可选）**. |
| Search other groups on request | Review **跨群用户上下文 → 跨群共享范围** before enabling **启用跨群用户上下文**. |

Cross-group history is off by default. If enabled, the default scope covers all enabled groups. For a smaller set, choose **指定群聊** and list both the requesting group and the source groups. Searches start in the current group. The model can explicitly expand to shared groups, exclude the current one, or focus on a permitted group number. Private conversations stay outside the archive.

### Cards

Each card type has separate switches for access, model updates and automatic loading. All three switches start off. To let the bot maintain notes, enable access and updates for the chosen type. Automatic loading is optional.

| Card | What it remembers | Default size | Default refresh |
| --- | --- | ---: | ---: |
| Personal · 全局个人上下文 | One member’s preferences, equipment, studies or ongoing plans, keyed by QQ ID | 1,000 characters | 20 rounds |
| Group · 群聊卡片 | This group’s nicknames, regular activities and shared interests | 600 characters | 10 rounds |
| Bot-wide · LLM 全局卡片 | Short reusable tips, such as which site to consult first | 600 characters | 10 rounds |

**Personal and bot-wide cards can carry information across groups even when cross-group history search is off.** They are shared within the active profile for this bot and adapter. Leave their access switches off if groups need separate memories.

- With automatic loading enabled, a nonempty card appears on the first eligible request. With a 10-round interval, a group card appears again on requests 11 and 21 if every reply completes. Each interval can be set to 2–100 rounds. Switch the interval off to load on every request.
- A personal card becomes due after the configured number of completed replies in that conversation, including replies to other people. The next request from that member loads it. Speaking again or reading a card with a tool leaves the schedule unchanged. Each profile, group and AstrBot conversation has its own counters.
- By default, tentative personal notes expire after 14 days and a personal card expires 90 days after its last change. Reading it does not extend its life. Group and bot-wide cards have no automatic expiry. Card retention is independent of message retention.
- A card read returns the full saved text. The model can replace outdated details and remove clutter when updates are enabled. A revision check protects concurrent edits. Overlong writes are rejected, and lowering a limit leaves existing text intact.

## QQ events and automatic reply recall

The archive records joins, departures, removals, mutes, uploads, role changes, requests, pokes and recalls. A poke records both participants when QQ supplies their IDs. A recall distinguishes the author from the person who withdrew the message. Empty events are skipped.

**基础设置 → 群消息撤回时同步撤回机器人回复** is off by default. When enabled, a recall by the author or a moderator stops pending reply segments for that specific message. The plugin also asks QQ to withdraw segments already sent through the triggering AstrBot event, including sends confirmed while the recall is underway.

When the plugin acts, it saves a searchable notice in the original profile. The notice explains that the original message was withdrawn first, describes the automatic response and flags failed or unconfirmed withdrawals. The bot can refer to that record later. The notice stays in history without posting anything to the group.

The [QQ bridge](DEPENDENCIES_eng.md) must report recalls and return message IDs. QQ can refuse withdrawal, and direct sends outside the original event may bypass the feature. Reply links remain usable for 24 hours across restarts and profile switches. Archived text and notices follow the history retention setting even after QQ withdrawal.

## Administrator commands

Only **AstrBot administrators** can run these commands. QQ group administrator status alone is insufficient. Replace `/` with your configured command prefix.

### In an enabled group

One active profile applies to **all enabled groups** on the same adapter and bot account. Each profile keeps its own archive, cards, indexes, conversation associations and loading counters. WebUI settings stay shared.

| Command | Action |
| --- | --- |
| `/cm help` | Show available commands. |
| `/cm list` or `/cm list 2` | Show the active profile and up to 20 profiles per page. |
| `/cm new` | Create and immediately select an empty profile with a short ID such as `ac1d`. |
| `/cm rename ac1d weekend` | Change the name while preserving the ID and contents. |
| `/cm switch ac1d` | Switch by ID or exact name. |
| `/cm del ac1d` | Review what deletion will remove and obtain the confirmation command. |
| `/cm del ac1d confirm` | Permanently remove the inactive profile’s memory and tracked AstrBot conversations across groups. |

Names accept 1–64 letters, digits, underscores or hyphens. Names must be unique and cannot collide with IDs. Switch away from a profile before deleting it. The original `default` profile is protected from deletion.

A new profile starts a fresh AstrBot conversation in each session. Switching back resumes the associated conversation on the next request. AstrBot’s own `/new` starts another conversation inside the selected profile and keeps its long-term memory. Configure personas in AstrBot separately.

### In a private QQ chat with the bot

| Command | Read-only result |
| --- | --- |
| `/cm card user 123456789` | The member’s personal card from the active profile. |
| `/cm card group 987654321` | An enabled group’s card from the active profile. |

Substitute the member’s QQ ID or group number. Enable access for that card type. The bot returns one forwarded node with the original text and line breaks, or a short status if the card is empty or expired. Viewing leaves revisions, expiry and loading counters unchanged.

## How the model searches

AstrBot exposes authorized tools separately from the conversation. Automatic loading can stay off. The chat model and provider must support tool calls, and the model decides when to use them.

| Tool | Use |
| --- | --- |
| `cm_search_memory` | Find earlier topics, agreements, or replies by keyword/meaning, QQ ID and date. |
| `cm_read_conversation` | Read surrounding messages or continue an oversized message. |
| `cm_get_user_memory` | Read one user's statements; an empty query returns recent messages without keywords. Use the bot QQ ID for its earlier replies. |
| `cm_get_personal_context` / `cm_update_personal_context` | Read or maintain one global card per member's QQ ID. |
| `cm_get_group_context` / `cm_update_group_context` | Read or maintain the current group's card. |
| `cm_get_bot_context` / `cm_update_bot_context` | Read or maintain the bot's global methods/reference card. |

Both search tools match an expression within a **single message**, newest first. An empty query lists recent messages under the chosen filters. Member lookups default to 50 messages per page. The bot can use its own QQ ID to find earlier replies.

| Expression | Meaning |
| --- | --- |
| `cat//dog adoption` | Require “adoption” and either “cat” or “dog”. Adjacent slashes bind before spaces. |
| `(cat adoption)//(dog rescue)` | Match either pair. Square brackets also group terms. |
| `'New Game'` or `"New Game"` | Single quotes ignore case. Double quotes preserve case. Both keep the phrase together. |
| `GPT //Gemini` | Require both `GPT` and the literal `//Gemini`. Whitespace on either side of a slash run makes it literal. |

A single slash is literal. Two or more slashes between adjacent terms mean OR. Quote complete URLs. Bare terms ignore case, Chinese keywords stay intact, and English identifiers have word boundaries. With embeddings enabled, the model can request `semantic=true` with a natural-language query.

The default native history window is 16,000 UTF-8 bytes. Automatic context is added separately. History searches default to 30 hits, with up to 4,000 characters per message excerpt and 30,000 per local result or 60,000 across groups. The model can request more of a long message or another page. These limits apply per call. AstrBot and the provider still control the complete context window.

## Storage and upgrades

The plugin stores incoming events and completed public model replies locally. The archive distinguishes text the model generated from a send that the plugin observed completing successfully. New timestamps use the host or container’s local time with its UTC offset. Earlier UTC timestamps stay unchanged. Retrieved text may reach your configured chat provider. Remote embedding providers also receive indexing and query text.

Stop AstrBot before copying its data. Back up AstrBot’s data and configuration, including the whole `data/plugin_data/astrbot_plugin_context_manager/` directory. It holds `memory.sqlite3` for the original profile, `profiles.sqlite3` for profile and reply associations, and `profiles/` for named archives. Replace only the plugin code on upgrade. Archives migrate automatically when opened. Versions before v1.9.1 require a matching pre-upgrade backup to roll back.

See [setup and troubleshooting](DEPENDENCIES_eng.md) for provider, bridge and storage requirements.
