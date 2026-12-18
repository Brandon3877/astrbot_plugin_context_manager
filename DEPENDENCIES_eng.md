# Context Manager · Setup and dependencies

[简体中文](DEPENDENCIES_zh.md) · [Quick start](README.md) · [WebUI settings (中文)](CONFIGURATION_zh.md)

**v1.15.0** · 蓝皮机Golem & ChatGPT

**Basic setup uses the Python environment already running AstrBot.** With a standard installation, you can install the [plugin](README.md) directly. There are no additional packages in `requirements.txt`.

## What you need

| Component | Requirement |
| --- | --- |
| AstrBot | 4.13.2 or later in the 4.x series, with the built-in agent. |
| QQ connection | A working aiocqhttp / OneBot v11 connection that delivers group events. |
| Python | Python 3.10+ with the standard `sqlite3` module. |
| Storage | A writable, persistent AstrBot data directory with room for chat history. |
| Chat model | Your existing AstrBot chat provider. The model and provider need tool calling for on-demand lookups and card updates. |

### SQLite and persistent storage

The plugin creates its local database under `data/plugin_data/astrbot_plugin_context_manager/`. SQLite needs no server, login or separate application. If AstrBot runs in a container, keep the AstrBot data directory on a persistent volume. The host or container’s time zone determines timestamps on new messages.

If you see `No module named sqlite3` or `No module named _sqlite3`, back up your AstrBot data. Repair the Python environment used by your launcher or container, or ask the hosting administrator for a build with SQLite support. Installing a separate database application or running `pip install sqlite3` will not repair the missing standard library module.

## Optional QQ capabilities

| Feature | What the QQ bridge must support |
| --- | --- |
| Private administrator card viewing | `send_private_forward_msg` and a working private chat with the bot. |
| Stopping an answer when a message is withdrawn | `group_recall` notices with the original message ID. |
| Withdrawing an answer already sent | Message IDs in send results and the `delete_msg` action. QQ can decline a withdrawal. |

These features use the existing QQ connection. For private card viewing, configure the requesting QQ account as an AstrBot administrator and enable access to the requested card type.

## Optional semantic search

Keyword, QQ ID and date filters work without embeddings. To search by meaning, choose an AstrBot embedding provider that supports the language used in your groups.

1. Configure the embedding provider in AstrBot. Enter any required credentials there. Confirm that its configured vector dimension matches the model output.
2. Copy that provider’s **`id`** into **语义搜索（可选） → 嵌入模型提供商 ID**. Keep API keys in AstrBot’s provider configuration.
3. Turn on **启用语义搜索**, save and reload if prompted. The default timeout is 20 seconds per request.
4. By default, indexing covers new messages received while semantic search is enabled. To include existing local history from enabled groups, turn on **为已保存的历史补建语义索引**. Use this option again after changing embedding models to index older messages for the new model.

Remote providers receive the text used for indexing and searches and may charge for it. Building indexes for saved history can generate many requests, including for inactive profiles. The plugin compares vectors locally. Turning semantic search off stops new embedding requests and keeps existing indexes.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The bot cannot find an older message | Check the active profile with `/cm list`, group access and retention. Only messages previously received by the plugin are available. |
| The model never opens a card | Enable the card’s access switch and check model tool support. Creating or editing a card also needs the update switch. Automatic loading skips empty cards and respects its interval. |
| History appears twice | Review AstrBot’s group memory and active reply settings. If it happens on a bare @mention, check whether 智能续聊 also adds context or the last 50 messages. |
| A semantic query fails | Verify provider ID, vector dimension and timeout. The model can retry with keywords. Automatic retrieval can fall back to keyword search. |
| A setting seems to have no effect | **运行日志 → 启用详细调试日志** shows loading counts and interval status without message or card bodies. |

> **Back up first.** Changing AstrBot’s group chat memory enhancement may reset AstrBot’s own conversations. The separate plugin archive cannot restore them. For backup and upgrade steps, see the [README](README.md).
