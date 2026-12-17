# Changelog

Authors: 蓝皮机Golem & ChatGPT

## 1.13.0 — 2026-12-17

- Added descriptions for group notices and requests. Recall records distinguish the original author, operator and target message. Empty events are skipped. Media-only messages and tool exchanges retain their content.
- Added the optional Chinese WebUI setting `basic.recall_replies`, off by default. When QQ reports a recalled trigger, the plugin suppresses pending replies and tries to withdraw delivered segments, including sends acknowledged during the recall.
- Added a short-lived reply ID table in the existing profile catalogue. Associations last 24 hours, survive restarts and profile switches, and are removed when their profile is deleted. Existing archive retention settings apply to the original messages and notice records.
- Uses the existing aiocqhttp adapter and SQLite. See the [setup guide](README.md) for bridge requirements.

## 1.12.0 — 2026-11-24

- Added private QQ administrator commands `/cm card user <QQ ID>` and `/cm card group <group ID>`. Each returns the full visible card from the active profile as one bot-authored forwarded node addressed to the administrator.
- The commands honor card access, enabled groups for group cards, and personal-card expiry. Viewing preserves saved text, revisions, timestamps and automatic-loading counters. No database migration or extra dependency is required.

## 1.11.0 — 2026-11-24

- Revised the Chinese and English personal-card instructions. A member can mention something once in ordinary conversation. If it would change a future suggestion or give the bot a specific reason to follow up, the model can save it in a few words. Examples include their university, current phone, favorite foods and actual exam or competition results.
- Guided group-card edits toward local nickname mappings, recurring activities and current arrangements. Both editors can remove filler, quotations, duplicates and superseded plans while preserving unrelated useful facts, even when a legacy card is full. Personal edits can also honor a request to forget a detail.
- Marked the member ID and revision as required where the card tools need them. Read-only tools describe lookup. After a successful edit the model gets a short reminder to return to the conversation.
- Existing cards are edited when the model uses an enabled update tool. This release adds no background rewrites, schema migration or dependencies. See the [evaluation notes](TESTING.md) for synthetic DeepSeek Flash trials and offline checks.

## 1.10.0 — 2026-11-18

- Match complete literal expressions in model-initiated message and user-history searches. Whitespace requires all operands in the same message. Tight slash runs (`//`, `///`, etc.) give alternatives and bind first. Parentheses and square brackets support nesting.
- Bare terms and single-quoted phrases ignore case. Double-quoted phrases preserve case. Spaced slash runs and quoted URLs can be searched literally.
- Apply group, user, date, snapshot and expression filters before taking the newest hits. Return zero hits when nothing qualifies, indicate additional matches, and position long-message excerpts at a matched operand.
- Default to literal lookup even with an embedding provider. Enabled deployments can explicitly select meaning-based lookup. Automatic recall and recent-user pagination keep their existing behavior.
- The existing schema-7 archive and its indexes work directly. No migration or additional packages are required from v1.9.1.

## 1.9.1 — 2026-10-30

- Add separate automatic interval switches for bot-wide and group cards, each on by default at 10 completed conversation rounds (range 2–100). Card access and automatic loading remain opt-in; saved switches are retained. Personal cards keep their 20-round default. Interval-off restores every-request loading; auto-off keeps on-demand tools.
- Keep one independent load marker per card type in each profile/group/AstrBot conversation. Global-card contents still cross enabled groups, while other groups cannot consume the local interval. All members' completed replies count. First nonempty loads, failed-request retries, duplicate suppression, restart persistence and profile switching follow the existing personal-card behavior.
- Record markers only for cards actually supplied on completed replies, preserve newer markers when replies finish out of order, and leave intervals unchanged by on-demand reads or card updates. Keep complete card contents and independent recent-message loading.
- Automatically migrate archive schemas 1–6 to 7 without changing saved messages, cards or existing personal counters; the profile catalogue remains schema 1. Document the changed default for existing automatic global/group cards, settings and backup/rollback guidance in both languages.
- Validate 205 offline tests on Python 3.10 and 3.13, including 11 new interval/migration regressions. No new dependencies, installations, live tests or background model calls.

## 1.9.0 — 2026-10-25

- Add administrator-only cm new / switch / rename / del / list commands and cm help. Use one active profile across enabled groups per adapter/bot; preserve stable short IDs and exact-name lookup. Paginate lists, validate names, and require confirmation to delete an inactive profile. Protect default.
- Preserve existing memory.sqlite3 as default. Isolate named profiles in separate SQLite archives, including all cards, indexes, snapshots and cadence counters. Persist selections and session ownership in a separate schema-1 catalogue; archive schema 6 and existing migrations remain unchanged.
- Route native AstrBot conversations before persona processing. New profiles begin with fresh history; switching back restores the associated conversation. Keep AstrBot new usable within each profile and preserve legacy conversations in groups not yet seen after a switch.
- Pin incoming events and delayed replies to their original profiles; revoke stale tool access across switches. Prevent deleted profiles from being recreated by delayed replies or embedding jobs. Maintain retention/indexing across live inactive profiles without mixing vector IDs.
- Delete only the requested profile's files and tracked native conversations. Keep failed cleanup retryable by ID and leave other profiles untouched. Pause native routing failures to avoid passing unrelated history.
- Explain command authorization, persona/configuration boundaries, backups and compatibility in Chinese and English guides. No new dependencies, live tests, installations or background chat-model calls.

## 1.8.0 — 2026-10-25

- Fix automatic context starvation when native history fills its window. Enabled recent messages, all three cards, automatic search results and poke annotations are attached independently. Keep message/count/per-result safeguards; never truncate automatic cards. Do not estimate a provider token window using UTF-8 bytes.
- Isolate failures by automatic source and expose content-free debug statuses. Keep current prompt/persona, other plugins' content, scopes, tool discovery and bilingual model communication unchanged.
- Track the last completed request's incoming trigger for automatic recent group messages. Preserve arrivals during generation, exclude the current trigger, retain new repeated human statements, and fall back to bounded recent records if retention removes the boundary.
- Add optional personal-card cadence: first eligible request, then after 20 completed conversations by default (2–100). Other members count; continued chatting does not reset the marker. Interval-off restores every-request loading; auto-off preserves on-demand access.
- Persist per-conversation counters and per-user load markers. Separate groups, AstrBot conversations, adapters and bots. Count complete public replies once; skip tool calls, chunks, failed/empty replies and duplicate callbacks. Commit loads on completion, allowing failed requests to retry. Keep a bounded 256-key duplicate window per conversation.
- Migrate schema 1–5 to 6 without changing archived messages/cards/indexes. Older releases require a pre-upgrade backup for rollback. No new dependencies, installation, live tests or background model calls.
- Offline regression checks and deployment verification steps are documented in TESTING.md.

## 1.7.0 — 2026-10-20

- Remove cumulative tool-call/text quotas and per-reply card-write quotas. Return complete stored personal, group and bot cards, independent of the initial conversation window and preceding tool activity.
- Keep independent character/count safeguards on history results, lossless long-message continuation and contiguous recent-user pagination. Default 4000 characters per message, 30000 per local result and 60000 per cross-group result.
- Preserve the initial rolling history window without tool reservations; optional cards load whole or are omitted. Add an explicit recent-group auto-loading switch, default off. No memory-policy/budget preamble when automatic loading produces no content; tools stay available even without room for a preamble.
- Add Simplified Chinese/English model-language selection covering request-local tool/parameter metadata, automatic instructions, omission labels, result-size reminders and routine errors. Preserve historical/card text, technical keys, WebUI language and other plugins' tool objects.
- Make all nine tool descriptions direct, explain scope/limits before calls, and retain proactive conversational card-maintenance guidance.
- Preserve group/bot/adapter isolation, numeric IDs, revision conflicts, expiry, semantic fallback and database schema 5. Ignore retired quota settings; preserve active saved switches. No new dependencies or background model calls.
- Offline checks and deployment guidance are documented in TESTING.md. No live AstrBot, QQ, embedding or model tests were run on the development PC.

## 1.6.0 — 2026-10-08

- Translate model-facing instructions, all nine tool descriptions and parameter explanations, card guidance, context labels and routine notices into conversational Chinese.
- Consolidate shared QQ-ID and card-revision reminders; use light, practical wording while retaining the same permission, validation, revision and budget enforcement.
- Replace initial JSON limits and per-result JSON usage with descriptive Chinese prose. Keep message/card data, identifiers, tool parameters and pagination fields structured; tool replies now combine JSON data with a text allowance footer.
- Account for actual rendered Chinese text during packing, pagination, failures and budget-only fallback; keep historical text unchanged and avoid exposing unexpected exception text.
- Preserve v1.5.0 dialogue priority, automatic-recall defaults, all data, settings and schema 5. No new dependencies or background model calls.
- Validate 152 offline tests on Python 3.10 and 3.13, including Chinese output and 24-message conversation-preservation checks. Model response quality still requires deployment comparison.

## 1.5.0 — 2026-10-05

- Prioritize normal recent dialogue and unrepresented group chatter before optional cards; remove the fixed half-budget native-history split and dynamically allocate retrieval space. No retrieval reservation when tools and auto recall are both off.
- Preserve labeled beginning/end excerpts for oversized latest text messages, with room for preceding dialogue. Keep tool exchanges and multimodal messages atomic. Show selected group evidence in chronological order and suppress duplicates of retained dialogue.
- Default automatic historical recall off while preserving explicit saved choices. Query only the current message; filter weak/generic lexical matches even with semantic ranking; cap automatic evidence at three hits/1024 conservative units and avoid empty-result injection. Explicit keyword/semantic tools remain available.
- Shorten policy and tool instructions; favor natural chatting, social continuity and quiet selective card maintenance. Preserve current input, persona, tool budgets, permissions and all card update safeguards.
- Rename Chinese budget labels to conservative text units, honestly reflecting UTF-8-byte accounting; retain saved setting keys/values. Keep schema 5 and all existing archive/card data; no new dependencies.
- Validate 142 offline tests on Python 3.10 and 3.13. Synthetic 24-message native retention improves from 12/6/0 to 24/24/24 across default/empty-card/populated-card cases. Actual conversational quality still requires matched deployment evaluation.

## 1.4.1 — 2026-10-02

- Add one group card per adapter, bot and group ID for established nicknames, recurring topics and shared games. Only the current group can read/update its card; cross-group history permissions do not broaden card access.
- Add group-card read/update tools and six Chinese settings. Access, updates and automatic loading default off; body cap defaults to 600 characters (maximum 3000), automatic allowance to 2400 and update attempts to one per reply.
- Encourage evidence-based, selective proactive maintenance. Support bounded paging, full replacement with revision checks, current-group clear, persistent storage and independent write balances within nine tools' shared call/text limits.
- Allocate optional group-card injection before bot-global/personal cards and recent history, inside the existing total budget. Keep all card types' scopes separate.
- Add schema 5's group-card table while preserving earlier messages, personal cards and bot-global cards. No new dependencies or background model calls.
- Validate 126 offline tests on Python 3.10 and 3.13 and update bilingual guides. No live AstrBot/QQ test was run on the development PC.

## 1.4.0 — 2026-10-01

- Archive completed public LLM-response hooks as assistant messages under the bot QQ ID, independently of send observation. Expose incoming/generated/sent/legacy source labels; never claim generated text proves delivery.
- Reconcile matching response/send records within an event, including streaming before/after/during the response hook. Snapshot outgoing text before mutation, reattach observers at decoration, preserve streamed whitespace and avoid nested-wrapper duplicates.
- Tell the model its bot QQ ID and how to retrieve its own earlier replies. Keep source-group authorization and existing history retention/search behavior.
- Add one global bot reference card per adapter/bot for short reusable methods and source preferences, separate from personal cards and cross-group history permissions. Default 600 characters, maximum 3000; no age expiry or accumulated revision history.
- Add two bot-card tools plus six Chinese settings. Access, updates and automatic loading default off; automatic budget defaults to 2400 within the existing total, update attempts default to one per reply. Seven tools share total calls/text; bot and personal writes have separate balances.
- Upgrade SQLite schemas 1–3 to 4 with a bot-card table and recording-source column, preserving existing archives and user cards. No new dependencies, model calls or live testing on the development PC.
- Validate 117 offline tests on Python 3.10 and 3.13 and update bilingual guides. Actual sending paths and model behavior still require deployment evaluation.

## 1.3.1 — 2026-09-29

- Encourage proactive, selective personal-card maintenance without waiting for an explicit memory request: new recurring preferences, ongoing goals, accepted decisions/next steps, corrections and completed work.
- Make a first substantive interaction sufficient for a small card; keep uncertainty in tentative notes and skip greetings, routine chatter, unchanged content and unaccepted assistant suggestions.
- Guide the model to reuse a complete current card/revision, otherwise read before merging, reserve read/write budget, and normally batch changes into one update before its final answer.
- Include the current speaker's known QQ ID in card guidance. Show proactive-write instructions only when updates are enabled; otherwise explicitly describe read-only access.
- Update both card tool descriptions, the Chinese update-switch hint and bilingual guidance, including deployment evaluation scenarios. Preserve settings/defaults, limits, expiry, revision checks and schema 3; no dependencies or extra model calls.
- Run the existing 101 offline tests on Python 3.10 and 3.13. Real-model prompt effectiveness requires deployment evaluation.

## 1.3.0 — 2026-09-29

- Add `exclude_current_group` to both search tools, filtering at storage before lexical/vector ranking and limits.
- Extend empty-query user lookups with chronological original-message pages, separate default 50 / maximum 200 cap, request/result counts, budget status and reply-scoped cursors.
- Add one global personal card per adapter/bot/QQ user, deliberately independent of cross-group message-search settings. New Chinese controls for access, current-speaker auto-loading and model updates all default to off.
- Add card read/update tools, complete replacement with optimistic revisions, explicit global clear, confirmed/current-work/tentative sections and a 1000-character default / 5000-character maximum body.
- Keep automatic card injection within the existing total budget. All five tools share call/text counters; update attempts also use a default two-write cap and report remaining writes.
- Expire unchanged draft lines after 14 days and unchanged card bodies after 90 days by default. No-op writes and unrelated edits do not refresh old drafts. Preserve empty revision markers, not revision history.
- Upgrade SQLite schemas 1/2 to 3 without changing existing messages, timestamps or indexes. No extra dependency, service installation or background LLM call.
- Update bilingual setup/dependency guides and Chinese settings. Validate 101 offline tests on Python 3.10 and 3.13; live deployment testing remains separate.

## 1.2.0 — 2026-09-29

- Record new messages with a persisted local timestamp and UTC offset, based on the AstrBot host/container timezone. Existing records keep their UTC display; numeric timestamps, indexes and snapshots are preserved.
- Automatically add the local-time column and upgrade archive schema 1 to 2. No manual SQL or new packages. Keep the pre-upgrade backup for rollback to 1.1.x, which does not support schema 2.
- Interpret offset-free search dates/times in host local time. Date-only end bounds use the next local midnight, honoring shorter/longer DST days; explicit offsets and Z remain supported.
- Disclose shared memory-tool call/result limits and text/cross-group balances before the first tool call. Return an updated usage object after results and, when space permits, statuses/errors. Usage overhead stays inside the same conservative budget.
- Guide the model to plan using the latest balance; count calls across all memory tools, including parallel calls and scope changes. Hide tools when the initial request lacks room for a budget notice.
- Retain configured limits, sharing controls, QQ-ID policy and poke attribution. Update English/Chinese guidance and add eleven offline regressions.

## 1.1.2 — 2026-09-28

- Preserve sender and target QQ IDs for poke events instead of collapsing them to `[Poke]`. Prefer original aiocqhttp notice fields, then event sender / `Poke.qq`; never use the animation ID as a recipient.
- Mark missing recipients as unknown and explicitly distinguish whether the target is the current bot. Record bot-origin poke notices as bot actions and retain direction on successful event-bound outgoing poke chains.
- Include a budgeted current-event description when a poke triggers an LLM request. Keep the original prompt and existing reply triggers unchanged.
- Tell the model not to assume legacy `[Poke]` records targeted the bot. Existing ambiguous history is not rewritten or guessed.
- Add ten offline poke regression tests and update both language guides. No configuration, dependency or database migration required.

## 1.1.1 — 2026-09-28

- Remove the current-speaker/current-message QQ-ID allowlist from tool handlers and database scopes. Any known numeric QQ ID can be queried, including one learned from earlier history, search results or another plugin.
- Add pre-call guidance in tool descriptions and context instructions: never invent or guess an ID or infer one from a nickname; ask or find evidence if unknown. ID provenance is advisory rather than enforced; numeric format remains validated.
- Keep exact user-ID filters for keyword and semantic search. Without a user filter, topic searches cover all speakers in the selected permitted groups. Conversation expansion applies the same group boundaries.
- Preserve current/shared/group selection, the disabled-sharing boundary, enabled/shared-group limits, adapter/bot isolation, retention, snapshot cutoffs and cumulative budgets.
- Update Chinese hints and both language guides. No configuration reset, database migration or dependency change. Validate with 60 offline tests on Python 3.10 and 3.13.

## 1.1.0 — 2026-09-28

- Add optional `search_scope` (`current`, `shared`, `group`) and `group_id` to all three memory tools. Default calls and automatic retrieval stay in the current group, even with cross-group permission enabled.
- Let the model explicitly widen to permitted groups, then focus on one source group or expand a returned hit. Group selection intersects the existing group/user/adapter/bot rules; disabled sharing cannot be bypassed.
- Add Chinese cross-group budget settings: 32000 total history/memory units and 8000 retrieval units by default, compared with the existing local 16000 / 4000. Existing larger local settings are preserved as the effective minimum for cross-group budgets.
- Grant extra retrieval allowance once per reply on an authorized cross-group call, within available model headroom. All scopes share usage and call counters; narrowing cannot remove already-returned evidence. Native/recent history is not rebuilt mid-reply.
- Allow focused follow-ups to revisit evidence seen through another scope, with repeated output still counted against the budget.
- Update both language guides and add scope/budget regression coverage. No database migration, package installation or new external dependency.

## 1.0.0 — 2026-09-28

- Raise memory-tool calls from default 3 / maximum 10 to **10 / 30**, and results per search from **8 / 30** to **30 / 100**.
- Raise total history/memory budget from **8000 / 64000** to **16000 / 256000**, recent messages from **60 / 500** to **120 / 2000**, and retrieval budget from **2000 / 16000** to **4000 / 64000**.
- Raise embedding timeout from **10 / 60 seconds** to **20 / 180 seconds**.
- Default cross-group scope to **全部已启用群聊** while keeping the cross-group switch **off**. Existing explicit settings are preserved; new defaults apply to fresh configurations and missing fields.
- Add prominent English and Chinese warnings: keeping AstrBot group chat memory enhancement enabled may duplicate context, while toggling it may reset AstrBot’s own LLM conversation history. The independent plugin archive survived the reported live test. Back up AstrBot data before changing the setting.
- Rework documentation for general users, add a Chinese quickstart, and update the runtime compatibility warning.
- Add regression coverage for release defaults, increased runtime caps, saved-configuration preservation, 100 search candidates and 30 tool calls.
- No new dependencies or database migration. Existing archives remain compatible.

## 0.1.0

Initial implementation: persistent SQLite archive, keyword search, bounded context, three memory tools, optional semantic search and opt-in cross-group user context. Received a successful user-reported live test before the 1.0.0 update.
