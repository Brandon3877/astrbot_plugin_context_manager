# Context Manager — Dependency and Setup Guide

**Authors: 蓝皮机Golem & ChatGPT**  
**Plugin version: 1.13.0 · 2026-12-17**  
Language: English · [简体中文](DEPENDENCIES_zh.md)

Basic mode requires **no additional Python packages or database server**. Use the existing AstrBot runtime. This guide lists setup steps; the plugin does not install an embedding service or another Python runtime. Future dependency changes will be documented here.

> **Before changing AstrBot’s group chat memory enhancement:** keeping it enabled can duplicate group context. Disabling or re-enabling it may reset AstrBot’s own LLM conversation history, as reported in live testing. Back up AstrBot data first and proceed with caution. The plugin’s independent archive survived that test; it cannot guarantee restoration of AstrBot’s reset history.

## Requirements

| Component | Requirement |
| --- | --- |
| AstrBot and Python | Targets AstrBot 4.13.2, its built-in agent, and Python 3.10+. Metadata allows AstrBot 4.x from 4.13.2; compatibility with every later version is not certified. |
| QQ connection | An existing working aiocqhttp / OneBot v11 connection managed by AstrBot. |
| Chat model | An existing AstrBot chat provider. Tool calling is needed for model-initiated memory searches; automatic retrieval works without it. No extra chat-model calls are used for memory consolidation. |
| SQLite support | Python’s standard-library `sqlite3` module; normally already included. |
| Storage | A writable, persistent AstrBot data directory with room for growing chat history. |
| Embedding provider | Optional, only for semantic search. |
| Extra plugin packages | None in v1.13.0. `requirements.txt` contains no package requirements. |

## Does SQLite need installing?

Usually **no**. SQLite stores data in a local file and needs no server, database account, password or network port. Standard Python installations normally include `sqlite3`; some minimal/custom runtimes omit it. See the [Python SQLite documentation](https://docs.python.org/3/library/sqlite3.html).

The plugin creates **AstrBot/data/plugin_data/astrbot_plugin_context_manager/memory.sqlite3** automatically. There is no need to create tables, edit the database, download a desktop database manager or install a package named `sqlite3` with pip.

If AstrBot reports `No module named sqlite3` or `No module named _sqlite3`:

1. Identify how AstrBot is installed: launcher, container, hosted service or manual installation.
2. Back up AstrBot data. Follow that deployment’s instructions to repair or replace its Python runtime with one that includes SQLite.
3. For managed services or packaged launchers, give the error to the maintainer and ask them to check the Python runtime actually running AstrBot.

Installing an unrelated Python interpreter or SQLite command-line application may not repair AstrBot’s runtime. There is no single installation command appropriate to all deployment methods.

## Install or upgrade the plugin

Follow [README.md](README.md) for installation and upgrade. Version 1.13.0 automatically migrates archive schemas 1–6 to 7, adding global/group-card load markers and preserving existing memory and conversation/personal-card counters. The profile catalogue remains schema 1. Each profile archive upgrades when opened. Stop AstrBot and back up the complete plugin data directory, configuration and AstrBot data before upgrading. No manual SQL or new packages are required. Releases before v1.9.1 cannot open schema-7 archives; restore the complete pre-upgrade backup if rolling back.

Existing access, automatic-loading, update switches and sizes are retained. Global and group cards each gain an independent interval switch, default on at 10 rounds (range 2–100); personal cards remain at 20 rounds. Each interval requires that card's access and automatic loading to be enabled. An existing auto-enabled global/group card adopts the new 10-round interval; turn its interval switch off to retain every-request loading. Counters use the selected profile's local SQLite archive and are separate per group/AstrBot conversation, without a scheduler, additional package or model call. See [README](README.md).

Local time comes from the machine or container running AstrBot, using the Python standard library. A UTC-configured container will still produce UTC local timestamps; use the deployment’s timezone settings if a different local zone is intended. No timezone package or database server installation is needed.

## Optional semantic search

Without embeddings, the plugin can save history and search by keywords, QQ ID, group and date. Semantic search helps match different wording with similar meaning. A normal chat-model subscription or API does not necessarily include an embedding model.

1. Choose an embedding provider supported by the AstrBot installation. For Chinese group chats, choose a model that supports Chinese retrieval. No particular vendor is required.
2. Obtain the embedding model name, API endpoint and any required API key from that service.
3. Add and test the embedding provider in AstrBot. Ensure its configured vector dimension matches the actual output. The [AstrBot knowledge-base guide](https://docs.astrbot.app/en/use/knowledge-base.html) describes embedding setup; this plugin does not require creating a knowledge base.
4. Copy the provider configuration’s **`id`** into **语义搜索（可选） → 嵌入模型提供商 ID**, then enable **启用语义搜索**. Use the provider ID, not the API key or ordinary chat-model name. Save and reload the plugin.
5. Leave **为已保存的历史补建语义索引** off to index only new messages received while semantic mode is enabled. Enable it to process saved, unindexed history from enabled groups. It does not download old messages from QQ. Changing embedding models also requires this option to reprocess older history.

Remote embedding services receive indexing/query text and may charge for usage. The timeout defaults to 20 seconds and can be set from 1 to 180 seconds. Automatic recall can fall back to keywords. Explicit semantic lookup reports provider failures so the model can retry with a literal query. The default keyword tool needs only the existing SQLite archive. Disabling semantic search stops new embedding requests and tasks while preserving indexes; remote requests already sent may still complete. Messages received while disabled stay keyword-searchable and require explicit historical indexing for later semantic use.

Vectors are compared locally; no separate vector server is needed. Performance depends on archive size. Local embedding services can be used if exposed through a compatible AstrBot embedding provider; their installation and hardware requirements depend on the selected service and are outside basic plugin setup.

## Cross-group context needs no extra service

**跨群用户上下文 → 启用跨群用户上下文** is independent of semantic search and **off by default**. The scope defaults to **全部已启用群聊** (all enabled groups). Enabling the switch grants a permission boundary. Automatic retrieval and tools with omitted scope stay in the current group. The model must explicitly choose `shared` or one permitted source group to retrieve cross-group evidence. To share only selected groups, choose **指定群聊** first and list at least two group IDs; both current and source groups must be listed and enabled in the basic settings.

Sharing stays within one adapter instance and bot account and excludes private chats. The selected-group list is ignored in all-enabled-groups mode. Tools use search_scope and group_id; no extra service is involved. Each history result has an independent size cap (default 30000 local / 60000 cross-group characters), with no cumulative quota and no effect on card reads. See [README](README.md).

Version 1.13.0 allows lookups by any known numeric QQ ID, including one learned from earlier history or another plugin. This requires no new integration or service. Tool instructions say never to invent IDs; configured group boundaries still apply.

## Global personal cards need no extra service

The plugin includes a bot-wide reference card (600 characters by default) and direct public LLM-reply recording. Both use the existing SQLite database and standard library. No embedding model, extra package or background LLM call is needed. Bot-card read/update tools require tool-calling support; automatic loading of an existing card does not. The new Chinese card access, update and automatic-loading switches all default to off.

Cards and recent-message pagination use the same local SQLite archive and standard library. Cards require no embedding model, new package or background LLM call. Model-driven reads and updates require tool calling; optional automatic loading can supply existing cards without it.

The access, automatic-loading and update switches in **全局个人上下文** all default to off; its interval switch defaults on but requires access and automatic loading. Personal cards intentionally bypass cross-group history-search settings within the same adapter and bot. Enabling them can carry remembered information between enabled groups even with cross-group message search disabled. See [README](README.md) for the size limit, independent controls and expiry rules.

## Software not required

Version 1.13.0 does not require PostgreSQL, MySQL, Redis, a vector database server, SQLite FTS extensions, Chinese segmentation packages, a GPU, CUDA or a local model runner. The plugin itself does not add a Docker requirement; the requirements of the existing AstrBot deployment still apply.

If a future version adds Python packages, they will be declared in `requirements.txt` with supported versions and setup instructions here. Installation failures should be diagnosed in AstrBot’s actual Python environment. There is no package-install command to run for v1.13.0.

## Compatibility and troubleshooting

Version 0.1.0 received a successful user-reported live test. Version 1.13.0 offline checks and deployment checks are recorded in [TESTING.md](TESTING.md); they do not certify every provider or AstrBot version. If setup fails, check plugin logs for configuration errors, data-directory permissions, provider-ID/dimension mismatches and tool-calling support. Detailed plugin logs report counts and fallback reasons without message bodies or API keys.

## Group cards in v1.13.0

Group cards store local nicknames, recurring topics and shared games in the existing SQLite database, with a default 600-character cap. Only the current group's card is accessible, independently of cross-group history settings. Access, updates and automatic loading have separate Chinese WebUI switches, all off by default. Reading/updating through tools needs tool-calling support; automatically loading an existing card does not. No new package, embedding model or background LLM call is required. See [the usage guide](README.md).

## v1.13.0 runtime requirements

Full card reads, independent history-result safeguards and the Simplified Chinese/English switch use the existing standard library and database. No translation service, tokenizer package or extra model calls are required. Tool metadata is localized per request; archive/card contents remain unchanged. Card wording was evaluated separately with synthetic conversations on the official DeepSeek API. See [README](README.md).

## Profile commands need no extra dependency

The administrator-only cm commands use standard-library SQLite and the inspected AstrBot built-in conversation manager. No scheduler, external database or extra model call is needed. Back up memory.sqlite3, profiles.sqlite3 and the entire profiles/ directory together with AstrBot data while stopped. Native conversations follow profile selection on each session’s next request. See [command and recovery guidance](README.md).

Private administrator card previews use the existing aiocqhttp adapter. The connected QQ bridge must implement `send_private_forward_msg`. No additional Python package is required. [Private commands](README.md)

Optional linked reply recalls use the existing QQ bridge. It must deliver `group_recall` notices, return `message_id` on sends and accept `delete_msg`. The plugin creates its reply ID table in `profiles.sqlite3` automatically. [OneBot notices](https://github.com/botuniverse/onebot-11/blob/master/event/notice.md) · [OneBot actions](https://github.com/botuniverse/onebot-11/blob/master/api/public.md)
