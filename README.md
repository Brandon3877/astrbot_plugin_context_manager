# Context Manager for AstrBot

**Version: 1.13.0**  
**Authors: 蓝皮机Golem & ChatGPT**

Persistent, searchable QQ group history, optional semantic search, and personal, group and bot-wide cards. For AstrBot's built-in agent, aiocqhttp and Python 3.10+. The integration targets the locally inspected AstrBot 4.13.2 interfaces; other versions/providers need deployment verification. [简体中文](README_zh.md) · [Settings](CONFIGURATION_zh.md) · [Dependencies](DEPENDENCIES_eng.md) · [Testing](TESTING.md).

> **AstrBot group chat memory enhancement:** leaving this enabled can duplicate group context. Disabling or re-enabling it **may reset AstrBot's own LLM conversation history**, as observed during user testing. Back up AstrBot data before changing it and proceed with caution. This plugin's separate archive survived that test; it cannot guarantee restoration of AstrBot's reset conversations.

## QQ group events and reply recalls

The archive records group joins, departures, removals, moderator changes, mutes, recalls, file uploads, nickname changes, group requests and other notices. For example, a moderator recall identifies both the original author and the operator. When the original is available in the same archive, the recall also includes its memory ID. Unknown events get a short label. Empty messages are skipped.

To link replies to recalls, enable **基础设置 → 群消息撤回时同步撤回机器人回复**. The switch defaults to **off**. If a member or moderator recalls a question, the plugin suppresses any remaining answer segments and asks QQ to withdraw each reply already sent through that message’s AstrBot event. If QQ confirms a send while the recall is being processed, the plugin also tries to withdraw that segment. Other questions from the same member keep their own replies.

The bridge must report group recalls, return message IDs and accept withdrawal requests. QQ can refuse a withdrawal. Direct sends outside the triggering event can bypass the plugin. While enabled, the plugin links replies by adapter, bot, group, original author and QQ message ID. These ID links in `profiles.sqlite3` are usable for 24 hours across restarts and profile switches. The regular cleanup task removes expired links. QQ recall affects delivery. Archived messages and recall notices follow the configured history retention period.

## Profiles and administrator commands

A profile contains its own message archive, keyword/vector indexes, personal cards, group cards, bot-wide card, native-history snapshots and automatic-loading counters. **One active profile applies across all enabled groups for the same adapter instance and bot account.** Profiles are not per member or per group. Cross-group history permissions still apply inside each profile; switching profiles never grants access to another group's history.

Use these commands in an enabled QQ group as an **AstrBot administrator**. QQ group administrator status alone is insufficient. Add your configured AstrBot wake prefix (for example, `/cm list`) or mention the bot according to its normal command settings. The commands are handled directly and do not require a model tool call.

| Command | Result |
| --- | --- |
| `cm` or `cm help` | Show help. |
| `cm new` | Create an empty profile, generate a short ID such as `ac1d`, and select it across groups. |
| `cm switch ac1d` | Select an existing profile. Exact names also work. |
| `cm rename ac1d a_meaningful_profile_name_without_white_spaces` | Change the display name; the ID and contents stay unchanged. |
| `cm list` | List profiles, marking the current one with `*`. |
| `cm list 2` | Read another page when there are more than 20 profiles. |
| `cm del ac1d` | Show the deletion scope and confirmation command. |
| `cm del ac1d confirm` | Delete an inactive profile's plugin memory and its tracked AstrBot conversations across groups. |

Names accept 1–64 Unicode letters/digits, underscores and hyphens, without whitespace. Names are unique within the bot/adapter and cannot collide with profile IDs; lookup is case-insensitive. IDs stay stable and are never reused. The ID `default` always identifies the existing pre-upgrade archive; it may be renamed but cannot be deleted. Select another profile before deleting an active one. Confirmation is required because deletion removes messages, cards, indexes and counters across groups, not merely the list entry. Backups are not deleted. If native-conversation or file cleanup fails, retry the reported `cm del <ID> confirm` command; the profile remains unavailable during cleanup.

Profile selection and names survive reloads/restarts. Active WebUI settings, including language, retention, embeddings, automatic switches and cross-group permission, are shared settings and do not change when switching profiles. Retention and enabled semantic indexing also cover inactive profiles. Incoming messages and late replies stay associated with the profile in which their event started; a switch revokes that request's subsequent memory-tool access, including after switching back.

### View a card in a private QQ chat

Send one of these commands directly to the bot from an account configured as an AstrBot administrator. Replace the example number with the member’s QQ ID or the group number. Use your configured command prefix if it differs from `/`.

| Command | Card returned |
| --- | --- |
| `/cm card user 123456789` | That member’s personal card in the active profile, shared across this bot’s groups. |
| `/cm card group 987654321` | The card for that specific enabled QQ group in the active profile. |

The bot sends one forwarded node back to the requesting administrator. Its title identifies the card and ID. The text keeps the saved wording, spacing and line breaks. Personal cards show each nonempty, unexpired section under its usual heading. A missing or expired card produces a short status message.

Enable the plugin and access for the requested card type. Automatic loading, model updates and cross-group history search can all stay off. Viewing is read-only and preserves the card revision, retention timestamps and automatic-loading counters. Private queries go directly to the plugin. The QQ bridge needs to support private merged forwards (`send_private_forward_msg`).

### Native conversations and personas

On the next model request in each group/session, the plugin selects that profile's associated AstrBot conversation. A new profile gets fresh native history; switching back resumes its previous conversation. Existing unassigned native history is preserved under `default`, including groups that have not spoken since the switch. AstrBot's own `new` command creates a new native conversation inside the currently selected memory profile; it does not erase that profile's long-term memory.

Native routing runs before AstrBot's persona hook. The plugin does not create or edit persona definitions: configure personas through AstrBot as usual. AstrBot's per-conversation persona and higher-priority session/default persona rules continue to apply. A profile is a memory selection, not a replacement for AstrBot's persona configuration.

This routing targets AstrBot's built-in agent and inspected conversation-manager interfaces. New/switch commands explain when those interfaces are unavailable. Routing failures pause the request instead of passing another profile's history. Other plugins, AstrBot's group-memory enhancement, manually supplied prompts and external knowledge stores remain independently managed; they can still supply their own background. The warning above about toggling AstrBot's group-memory enhancement still applies.

## Automatic loading and cadence

Fixed a shared automatic-loading failure: native conversation could fill the initial window, leaving no space for enabled recent group messages, group cards, bot-wide cards, personal cards, automatic search results or poke annotations. These additions now use their own safeguards and are attached independently of the native-history window. A failure in one automatic source leaves the others and on-demand tools available. The plugin also stops treating a provider's token limit as a UTF-8 byte allowance; AstrBot manages the complete model window.

Recent group messages now start after the trigger for the last completed conversation and stop before the current trigger. Messages arriving while the bot generates a reply remain eligible for the next request. The first request in a conversation, or a missing boundary after retention cleanup, uses the bounded recent window. New human messages with repeated wording are retained after a known boundary; duplicate bot replies already present in native history are skipped.

Personal cards have an optional interval: **全局个人上下文 → 按对话轮次间隔自动载入个人上下文**, on by default, with **个人上下文自动载入间隔（对话轮数）** default **20**, range **2–100**. Personal-card access and automatic loading must also be enabled. The first eligible request loads the full card; after 20 completed replies since that load, the member's next request loads it again. Conversations with other members count, and the same member speaking again does not reset the count. Turning the interval switch off restores loading on every request; turning automatic loading off leaves on-demand tools available.

Each of **LLM 全局卡片** and **群聊卡片** now has its own **按对话轮次间隔自动载入…** switch (default on) and **…自动载入间隔（对话轮数）** setting (default **10**, range **2–100**). Enable that card's access and automatic-loading switches to use it. A nonempty card loads on the first eligible request, then after 10 completed conversations; for continuous successful requests this means requests 1, 11, 21, and so on. Turn its interval switch off for every-request loading, or turn automatic loading off for on-demand access only. Existing access/automatic/update preferences are retained; an existing auto-enabled global/group card adopts the new 10-round interval on upgrade.

The three card schedules are independent. The personal-card default remains 20 rounds. Global-card content is shared across enabled groups within the selected profile, but its loading marker is local to each group and AstrBot conversation, just like the group card's marker. Other groups' activity cannot consume this conversation's interval; all members' completed replies within this conversation count. Switching profiles restores each profile's own counters. Card reads and updates through tools do not reset these intervals. A due request supplies the latest saved full card, so edits made between loads remain available on demand before the next refresh.

Counts are scoped to the current profile, group and AstrBot conversation, with separate last-load markers for each QQ user, the group card and the global card; adapter and bot accounts remain isolated. A new conversation or another group gets an initial load. Counts survive reloads/restarts. Only complete public model replies advance them; tool calls, streaming chunks, empty/failed replies and duplicate response callbacks do not. A load is committed only after its reply completes, so failed requests can retry. This counts model completion, not QQ delivery receipts. Empty/missing cards do not start a waiting interval, and on-demand reads or updates do not reset it.

This is a predictable refresh rule, not a claim that the model has forgotten someone. It adds no background model calls. Debug logging reports which automatic sources loaded, were empty, failed, or are waiting for their interval, without logging note/message bodies.

## History tools and result safeguards

Card reads now return the **complete stored card**, including its revision. A previous search, a small initial conversation window, or an old saved quota cannot cut the card off. The plugin no longer imposes cumulative tool-call, returned-text, or card-update quotas. Failed attempts do not consume a quota.

History tools retain safeguards for a single oversized message or a broad result. Every call gets an independent allowance:

| Safeguard | Default | WebUI range |
| --- | ---: | ---: |
| Search hits per call | 30 | 1–100 |
| Recent user messages per page | 50 | 1–200 |
| Characters per archived message excerpt | 4000 | 256–20000 |
| Characters per local history result | 30000 | 2000–200000 |
| Characters per cross-group history result | 60000 | 2000–400000 |

Result lengths count Unicode characters in the actual output, including JSON escaping, metadata and the short reminder. The effective cross-group result limit is at least the local limit. These history-result settings **do not truncate cards**. Card body limits still prevent notes from growing forever: personal 1000 characters by default (maximum 5000), group/bot 600 each (maximum 3000).

The rolling native conversation window is **近期会话窗口大小（UTF-8 字节）**, default 16000. It uses conservative UTF-8 bytes plus framing, not model tokens, and bounds only native history. Enabled automatic content is added separately; tools keep independent per-result safeguards. AstrBot and the provider still enforce the complete model window, timeouts and agent-loop limits. Very large configured automatic additions can therefore still exceed a model window; adjust their per-result/card sizes for that deployment.

## Tool discovery without automatic loading

AstrBot supplies enabled tools through the model's tool schema, separately from ordinary prompt text. Each of the nine descriptions now starts with its practical purpose. Relevant scope, known current QQ IDs, history result limits and card size caps appear in the tool metadata.

With all automatic options off, the plugin adds **no memory-policy or allowance preamble**. It still archives messages, manages the existing rolling history, and makes authorized tools available. If a group event triggers a model request, it includes a short description of what happened, such as who poked whom.

For on-demand memory, leave these switches off:

- **近期会话窗口 → 自动补充近期群聊** (default off).
- **历史检索 → 回复前自动检索相关记忆**.
- The automatic loading switch under each of the three card sections.

Enable each card's access switch to expose its read tool, and its update switch to expose its write tool. History tools have their own switch. Tool calling must also be supported/enabled by the chat model, provider and AstrBot configuration. The plugin does not force a tool call or promise the model will choose one. AstrBot's `full` schema mode supplies descriptions and parameters together; the inspected `skills_like` mode supplies descriptions first and fetches parameter schemas when needed. Both use the localized request copy. AstrBot's own tool instructions remain controlled by AstrBot.

| Tool | Use |
| --- | --- |
| `cm_search_memory` | Find earlier topics, agreements, or replies by keyword/meaning, QQ ID and date. |
| `cm_read_conversation` | Read surrounding messages or continue an oversized message. |
| `cm_get_user_memory` | Read one user's statements; an empty query returns recent messages without keywords. Use the bot QQ ID for its earlier replies. |
| `cm_get_personal_context` / `cm_update_personal_context` | Read or maintain one global card per member's QQ ID. |
| `cm_get_group_context` / `cm_update_group_context` | Read or maintain the current group's card. |
| `cm_get_bot_context` / `cm_update_bot_context` | Read or maintain the bot's global methods/reference card. |

Both history search tools match the complete expression against a single archived message. Matches appear newest first. Use a space for AND and two or more adjoining slashes for OR. OR binds first, so `cat//dog adoption` requires “adoption” plus either animal. Parentheses or square brackets can group expressions, as in `(cat adoption)//(dog rescue)`.

- `GPT //Gemini` requires both `GPT` and the literal text `//Gemini`. A slash run touching whitespace on either side stays literal. A single slash always stays literal.
- Bare words and single-quoted phrases ignore case. Double quotes preserve case. For example, `'New Game'` matches “new game”, while `"New Game"` matches the capitalization shown. Spaces and slashes inside quotes are literal. Quote a complete URL to search for it. Inside a quote, a backslash can escape the matching quote or another backslash.
- Chinese keywords match contiguous text. ASCII letters, digits and underscores at a keyword’s edges have word boundaries, so `steam` can match `用Steam玩` and excludes `steamboat`. If a search returns zero hits, the model can try another expression or read nearby replies around a known hit. The tool reports `more_matches` when additional matching messages exceed the displayed results.
- An empty query lists recent messages under the supplied filters. An empty user-history query keeps its recent-message pagination. With embeddings configured, the model can explicitly pass `semantic=true` and a plain-language query to search by meaning.

Search defaults to `search_scope=current`. With cross-group history enabled, `shared` searches permitted groups, `exclude_current_group=true` excludes this group, and `group` with `group_id` focuses on one permitted source group. A known QQ ID may come from earlier chat or another tool; it need not be mentioned in the current message. Numeric format and scope checks still apply. Source/destination groups, adapter instance, bot account, retention period and the request's snapshot cutoff remain enforced.

Use `next_offset` with `cm_read_conversation` to continue long messages; use `radius=0` for just the target. For other-group results, retain an authorized scope. An empty-query user lookup returns `next_cursor` for the next older page; keep the same user, dates and scope within the current reply. Search results can be narrowed by date/group/topic when a result is too broad. Data remains structured JSON, followed by a plain-language size reminder for history results. Card/status replies contain JSON without a balance footer. `budget_limited` in recent-message results is retained for compatibility and now means **this page's size cap**, not an exhausted shared quota.

## Language

Select **基础设置 → 与模型沟通的语言 → 简体中文 / English** (default 简体中文), save, and reload the plugin if the WebUI requests it. The next model request uses that language for tool descriptions, parameter explanations, automatic context labels, long-history omission markers, status/error explanations and size reminders. A configuration change invalidates already prepared requests' memory access; start a new request to use the new settings.

The switch does not translate archive text, card contents, technical field names, WebUI labels, or AstrBot/other plugins' instructions. It does not force the bot's conversational reply language. Localization uses per-request copies of this plugin's tool metadata; it does not change other groups' active requests or other plugins.

## Cards and conversational continuity

| Card | Scope and purpose | Default body size |
| --- | --- | ---: |
| Personal | One card per adapter, bot and QQ user across enabled groups: preferences, interests, meaningful developments and ongoing topics. **Independent of cross-group history permissions.** | 1000 |
| Group | One card per adapter, bot and current group: established nicknames, recurring topics and games. Other groups' cards cannot be read through this tool. | 600 |
| Bot | One card per adapter and bot across enabled groups: brief reusable lookup methods and known reference sources. **Independent of cross-group history permissions.** | 600 |

All card scopes below are within the selected profile. Access, updating and automatic loading are independent switches, all off by default. Enabling personal or bot cards can carry information across groups even when cross-group history search is off. Leave their access switches off if that continuity is unwanted.

When updates are enabled, the model can save a detail volunteered in ordinary chat if it would improve a later answer. A personal card might say “Pixel 8 · architecture major · school programming contest: silver”. A group card might say “Sunday 20:00 board games · signup: Ahe (QQ 222222)”. Brief entries leave room for the next useful fact. The model can replace an old plan with its outcome, keep a still-relevant preference, or drop duplicate chatter and quotes from a crowded card. An existing card is edited when the model uses the update tool. Enabling this release does not start a bulk rewrite. A member’s request to forget a detail applies to the card; the message archive has separate retention.

Updates replace the full card using `expected_revision`. Read the complete card first or reuse a fully auto-loaded copy, merge useful old and new information, and retry a revision conflict after rereading. `clear=true` with empty content explicitly clears it. Oversize writes are rejected; lowering a size limit never cuts off existing saved text. The optional `offset` read argument remains accepted for compatibility, but `offset=0` returns the entire card.

Personal cards have `confirmed`, `current_work` and `tentative` sections. Tentative notes are one per line and default to 14 days of validity; unchanged lines keep their original expiry. Personal cards unchanged for 90 days expire by default. Reads and identical updates do not extend expiry. Empty revision markers prevent stale overwrites. Group/bot cards have no automatic expiry. Card retention is separate from message retention; deleting a source message does not automatically remove a card.

Enabled automatic cards are attached in full when present, independently of native history and automatic transcript size. Each card type follows its own interval when enabled; switching its interval off restores every-request loading. Automatic recent group messages have a count cap (default 120), the configured per-message character cap and the local history-result character cap (default 30000); excess content is excerpted/marked and remains searchable. Optional older-history retrieval stays conservative: current-message query, lexical relevance gate, at most three hits within 1024 conservative byte units. Explicit semantic searches remain available.

## Archive and optional semantic search

Incoming messages and completed public LLM replies are archived locally. Bot replies use the bot QQ ID and `role=assistant`. `record_kind=incoming` means an incoming event; `llm_response` means generated text without delivery confirmation; `sent` means an observed sending call returned successfully; `legacy` means the older recording source is unknown. Successful sending is not a QQ read receipt.

Matching generated replies and event-bound sends are reconciled, including streamed segments; transformed output can remain a separate variant. Tool-call intermediates and the separate private reasoning field are excluded. Sends outside the observed event or environments bypassing AstrBot's hooks may not be captured. Previously unrecorded messages are not recovered automatically.

Pokes retain sender and target IDs; a missing target stays unknown. New message display timestamps use the AstrBot host/container's local timezone and carry an offset. Old UTC entries stay unchanged. Dates without an explicit offset use local time; an end date includes that calendar day, while an end timestamp is exclusive.

Keyword search works without extra services. Explicit semantic lookup searches vectors from the configured AstrBot embedding provider. If the provider is unavailable, the model can retry with keywords. Automatic recall continues to combine keyword and semantic candidates when enabled. Remote embeddings send indexed/query text to that service and may incur charges. Switching providers/models keeps incompatible indexes separate. See the [English dependency guide](DEPENDENCIES_eng.md) or [中文依赖指南](DEPENDENCIES_zh.md); this release installs nothing.

## Installation and upgrade

1. Stop AstrBot and back up its data, including `data/plugin_data/astrbot_plugin_context_manager/` and the plugin's saved configuration.
2. Extract the release ZIP into `AstrBot/data/plugins/`, producing `astrbot_plugin_context_manager/main.py`, `metadata.yaml` and `_conf_schema.json` directly inside that plugin folder. Avoid an extra nested copy.
3. Replace plugin code when upgrading; preserve the separate plugin data directory. Start AstrBot, review the Chinese WebUI settings, then save/reload as needed.
4. Choose enabled QQ groups. Keep optional features off initially, or retain the choices appropriate to the deployment.

There are no extra Python package requirements and no SQLite server to install. The plugin creates `AstrBot/data/plugin_data/astrbot_plugin_context_manager/memory.sqlite3`. For a consistent backup, stop AstrBot and copy the whole data directory.

v1.13.0 uses the same archive format as v1.9.1, including its automatic upgrade of archive schemas 1–6 to schema 7, adding independent group/global-card load markers while preserving messages, cards, indexes, recent-message boundaries and existing personal-card counters. The separate profile catalogue remains schema 1. Existing data stays in `memory.sqlite3` as default; `profiles.sqlite3` stores selection/session mappings, and `profiles/<internal-ID>.sqlite3` stores each named profile. Each archive upgrades when opened. Back up the entire plugin data directory together with AstrBot data and configuration while stopped. No manual SQL, data copying or new dependency is required. Releases before v1.9.1 cannot open schema-7 archives; restore a consistent pre-upgrade backup for rollback.

The archive covers messages observed by the plugin; it does not download past QQ history. History import, automatic AI summaries, OCR and audio transcription are outside this release. Storage grows until message retention or manual administration removes data. No background LLM calls are added.

See [TESTING.md](TESTING.md) for offline checks and deployment comparison steps, and [CHANGELOG.md](CHANGELOG.md) for previous releases.
