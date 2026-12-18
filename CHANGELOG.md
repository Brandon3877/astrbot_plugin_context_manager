# Changelog

[English guide](README.md) · [中文使用指南](README_zh.md)

蓝皮机Golem & ChatGPT

## 1.15.0 — 2026-12-18

- Split recent group messages and native conversation history into separate WebUI sections. Both switches operate independently.
- Let AstrBot manage conversation history by default, including on upgrades. Enable the native window to use the previous byte limit and batch trimming.
- Preserve existing group supplementation settings and migrate saved window limits and reserve percentages. Search, archive data, profile selection and card schedules are unchanged.

## 1.14.0 — 2026-12-18

- Batch older exchanges out of the native history window only when it overflows. The new `context.trim_reserve_percent` setting defaults to 25. Set it to 0 for the previous behavior.
- Prefer complete turns, keep tool calls with their results, and keep AstrBot checkpoints attached to their messages. Preserve leading persona examples when they fit alongside the latest exchange.
- Share one bounded history between the request and automatic recall. Diagnostic logs show the retained byte count and message counts. Archive formats, tools and card schedules are unchanged.

## 1.13.2 — 2026-12-18

- Kept memory tool definitions stable across changes in time, QQ accounts, groups and cross-group access. The current request carries these details once, alongside any automatically loaded notes, in the selected model language.
- Marked the combined note as temporary on supported AstrBot versions. Older versions continue to use the archive marker to filter previous notes.
- Preserved the recent conversation window, access checks, card loading intervals and storage format. Existing installations need no configuration changes.

## 1.13.1 — 2026-12-17

- Added a searchable notice when a recalled message causes the bot to stop an answer or try to withdraw replies. It explains which message was recalled first and records failed or unconfirmed withdrawals.
- Grouped withdrawal attempts for multi-part replies in the original profile. The notice uses the configured model language and stays out of the QQ chat.

## 1.13.0 — 2026-12-17

- Added descriptions for QQ group notices, membership changes, uploads, requests and recalls. Recall events distinguish the original author from the operator. Empty messages are skipped.
- Added optional linked reply recall, off by default. The plugin can suppress pending segments and ask QQ to withdraw replies already sent. Reply associations last 24 hours across restarts and profile switches.

## 1.12.0 — 2026-11-24

- Added private, read-only AstrBot administrator commands `/cm card user <QQ ID>` and `/cm card group <group ID>`. Each returns the visible card from the active profile as one forwarded node.

## 1.11.0 — 2026-11-24

- Updated personal and group card guidance in both languages. The model can keep useful details from everyday chat, correct old entries and free space by removing repetition.

## 1.10.0 — 2026-11-18

- Added precise keyword expressions for message and member searches. Spaces require all terms, `//` joins alternatives, and quotes and brackets support phrases and grouping. Optional semantic search remains available.

## 1.9.1 — 2026-10-30

- Added separate refresh intervals for group and bot-wide cards. Both default to 10 completed rounds when automatic loading is enabled. Archive schema 7 stores these counters.

## 1.9.0 — 2026-10-25

- Added administrator-managed memory profiles shared across enabled groups. Each profile has separate messages, cards, indexes and AstrBot conversation associations. Existing data remains in `default`.

## 1.8.0 — 2026-10-25

- Fixed missing automatic context when the native conversation window was full. Recent group context now includes messages received while a previous answer was being generated.
- Added a personal-card refresh interval, defaulting to 20 completed replies.

## 1.7.0 — 2026-10-20

- Added a choice of Simplified Chinese or English for model instructions and tools. Card reads now return the complete text. History size limits apply independently to each call.

## 1.6.0 — 2026-10-08

- Introduced Chinese tool descriptions, shorter reminders and plain-language usage reports.

## 1.5.0 — 2026-10-05

- Gave recent dialogue more room, reduced duplicate context and narrowed automatic retrieval of older messages.

## 1.4.1 — 2026-10-02

- Added a card for each QQ group to remember local nicknames, recurring activities and shared interests.

## 1.4.0 — 2026-10-01

- Made completed public bot replies searchable by the bot’s QQ ID. Added a bot-wide card for reusable methods and reference sources.

## 1.3.1 — 2026-09-29

- Updated guidance so the model can save useful personal details during ordinary conversation without waiting for a separate request.

## 1.3.0 — 2026-09-29

- Introduced personal cards shared by QQ ID across groups. Added keyword-free recent member lookups and an option to exclude the current group from shared searches.

## 1.2.0 — 2026-09-29

- Started recording new message timestamps in the host’s local time with a UTC offset. Added tool usage guidance before calls.

## 1.1.2 — 2026-09-28

- Recorded both the sender and target of QQ pokes when available.

## 1.1.1 — 2026-09-28

- Enabled history lookups using a known QQ ID from earlier conversations or another tool.

## 1.1.0 — 2026-09-28

- Added explicit search scopes for the current group, all authorized groups or one selected group. Added a separate size allowance for cross-group results.

## 1.0.0 — 2026-09-28

- Raised search and context limits. Cross-group search remains off by default and covers all enabled groups when first enabled unless a smaller set is chosen.

## 0.1.0

- Introduced local SQLite history, a rolling conversation window, three history tools, keyword search and optional semantic retrieval.
