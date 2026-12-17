# Validation and deployment checks

Version: **1.13.0** · 2026-12-17  
Authors: 蓝皮机Golem & ChatGPT

## v1.11.0 synthetic card-editing trials with DeepSeek Flash

On 2026-11-24 we tested the v1.10.0 wording, revised the prompts over several rounds, and ran 29 synthetic conversations on the release wording and tool schemas. We used the official `deepseek-flash` API with automatic tool choice, a short group-chat persona and fictional messages. The model could call the plugin's real tools against temporary SQLite archives. We checked the saved card contents after each conversation. No AstrBot process or QQ connection was started.

The final trials covered 15 conversations with on-demand cards and thinking disabled, nine with on-demand cards and thinking enabled, and five with automatic card loading enabled and thinking disabled. Nonempty cards were supplied when due. An empty card added no text. The final trials used the tool parameter format of the local AstrBot version, including the required fields supplied by the plugin.

| Scenario | What was actually saved |
| --- | --- |
| A member mentions their university, major and Pixel 8 while asking how to light a photo | The baseline read cards but saved nothing. Both final on-demand runs kept the university, major and phone without saving the photography question. |
| An algorithm competitor reports a silver medal | The baseline left the preparation note in place. All three final runs replaced it with the result and kept the unrelated Python preference. An English race scenario also kept the vegetarian preference and the half-marathon time. |
| A 981-character personal card is almost entirely repeated chat | The final non-thinking on-demand run cut it to 38 characters across both sections. It retained handedness, climbing, the current phone and training for a December competition. The baseline also removed repeated chatter but kept the one-off filming request. |
| A 597-character group card has a new weekly game time and a local alias | All three final runs kept the new Sunday 20:00 time, nickname mapping and organizer in 58–75 characters. One also copied the local alias onto the personal card. |
| A preference appears inside a dinner question | The tomato-hotpot and coriander preferences were saved in both final on-demand runs and skipped in the automatic-loading run. On a new wonton example, the thinking run saved the preference and the non-thinking run skipped it. |
| Casual chatter, a borrowed phone, a fictional university or a one-off game | No writes in the six final trials assigned to these controls. In a separate mixed example, one run kept a one-night delay alongside a valid recurring book-club arrangement. |
| A member asks to forget their school and mentions their favorite ice cream | Both final runs removed the school, kept the unrelated hiking preference and saved the ice cream flavor. |

These examples measure individual choices on a small set of conversations. The same model can miss a useful note, keep a disposable detail, or mention an edit in its reply. We did not estimate a success rate for real groups. The plugin adds no provider call or API key requirement for this release. The two API modes are described in [DeepSeek's thinking-mode guide](https://api-docs.deepseek.com/guides/thinking_mode/).

## Offline validation

The offline suite uses temporary SQLite databases, synthetic records, fake embedding providers and narrow AstrBot interface doubles. No dependencies are installed.

The release suite passed **233 tests on both Python 3.10 and Python 3.13**. Run from the plugin folder:

```text
py -3.10 -m unittest discover -s tests -q
py -3.13 -m unittest discover -s tests -q
```

v1.13.0 adds 13 regressions covering notices and requests, blank entries, media and tool history, quoted message IDs, current and recent context, recall before generation, concurrent sends and recalls, streamed and segmented answers, moderator recalls, duplicate notices, unsupported sends, missing IDs, disabled settings, scope checks, reloads, profile switches and expiry.

A separate offline check exercised the installed aiocqhttp notice converter, sender, stream buffer and merged-forward serializer with a simulated QQ client. The mock received three withdrawal requests for the streamed text, image and forward. A subsequent send was suppressed. Actual withdrawal depends on the bridge delivering notices and receipts and QQ accepting the withdrawal.

v1.12.0 adds seven private card-command regressions covering authorization, direct-message routing, malformed inputs, card access, allowed groups, profile and account isolation, full text, missing and expired cards, a configuration change during a read and failure to forward. A database comparison verifies that previewing an expired draft or card leaves the stored row unchanged.

An additional offline check ran the locally installed AstrBot node serializer and aiocqhttp send methods with a mock QQ connection. A private command for another member produced one `send_private_forward_msg` addressed to the requesting administrator. The node used the bot’s QQ ID, and its single text segment preserved spaces, line breaks and literal CQ-looking text.

v1.11.0 checks the localized card instructions, required fields, group-specific content guidance and independent read-only behavior for personal and group cards.

v1.10.0 added checks of the actual search and user-history tool handlers with the three-alias GTA query, Chinese distractors, quote case, slash spacing, nesting, result limits, archive scope, deep excerpts, and explicit embedding selection. Tests also inspect the localized query schema presented to the model.

v1.9.1 added 11 global/group-card interval and migration regressions while retaining v1.9.0 profile and v1.8.0 automatic-loading/personal-cadence coverage. Retained checks continue to cover storage, scopes, replies, timestamps, revisions and conversational context.

- Independent default 10-round global/group intervals alongside personal cards at 20; all members count, interval-off loads every request, and auto-off preserves on-demand reads.
- Failed/empty/tool/streaming replies retry loading; empty cards load immediately once populated. On-demand reads and updates do not postpone the automatic refresh. Late replies and duplicate callbacks preserve the newest marker.
- Persisted global/group markers across reloads, independent first loads and counters in other groups/conversations, and isolated/restored counters across profiles.
- Archive schema 6-to-7 migration preserves messages, cards, personal markers, completion counts, recent boundaries and duplicate keys; new card markers begin unset and load on the first eligible request. Validate defaults and the 2–100 range for both new settings.

- Administrator-only command dispatch, exact cm namespace, wake requirements, help/invalid input, blocked private/disabled groups and command exclusion from the archive/model path.
- New/switch/list/rename flow, stable IDs, exact case-insensitive names, collisions, malformed/path-like names, 20-row pagination, default protection and explicit inactive-profile deletion confirmation.
- Cross-group selection with history permissions still enforced; separate archives and all three card types; adapter/bot isolation and rejection of tampered profile scopes.
- Native-history restoration, new empty profiles, legacy groups first seen after a switch, AstrBot new inside a profile, restart persistence, routing before persona processing and preservation of later hook additions.
- Late replies and sends stay in their source archive and native conversation. Switches revoke old requests, including after switching back, while queued writes and delayed semantic results cannot cross profiles.
- Atomic event binding, full deletion, late callbacks after deletion, retryable file/native cleanup failures and protection of unrelated conversations. Retention includes inactive profiles; background vector writes keep profile identity even when numeric message IDs collide.
- Fresh per-profile personal-card counters and restored cadence after switching back. Unsupported native managers reject creation/switching; routing failures stop the request while preserving previous history.

- Reproduce v1.7.0's automatic-content starvation using saturated native history and large recent-message batches. Verify recent messages, all three cards, automatic search and poke annotations survive, while native-history, message and history-result limits still hold.
- Source-specific read/search/progress failures leave unrelated automatic sources and on-demand tools working. Current prompt/persona and other plugins' content stay intact; repeated request-hook execution does not duplicate the block.
- Recent records begin after the prior successful request's trigger: messages arriving during generation survive, failed requests do not advance the boundary, repeated new human wording remains, and retention/SQLite row-ID reuse falls back safely.
- Personal cards load initially and again after 20 completed replies. Other members advance the counter; continued conversation does not reset it. Validate the 2–100 range, every-request toggle, automatic-off access, empty-card behavior, duplicate callbacks/events, failed/tool/chunk replies, restart persistence, group/conversation/account isolation, concurrent completion and revocation.
- Schema 5-to-7 migration preserves archives and all card types. Existing older-schema migration checks continue to pass.

- Full 5000-character personal and 3000-character group/bot reads despite old saved tiny quotas, zero initial headroom, more than 30 queries, repeated reads and updates. Failed attempts do not prevent corrected writes. Lowered card caps preserve existing content; new oversize writes remain rejected.
- Independent 30000/60000 default result limits, smaller configured results, per-message excerpts, maximum hit counts, anchor visibility, repeated/concurrent queries and unchanged per-call allowances.
- More than 30 continuations of a long Unicode/JSON-escaped message reconstruct its exact original text. Small pages traverse 90 recent messages in order without skipping; cursor scope, request cutoff, user and date checks remain active.
- Both languages for all nine tool descriptions and parameters, result-size prose, errors, automatic context and omission labels. Localization preserves callable handlers and original metadata, other tools and card/archived text. Changing configuration invalidates an already prepared request.
- No automatic policy/allowance injection when automatic features are off. All authorized tools remain visible with zero initial headroom. Enabled nonempty cards are complete even when native history has filled its separate window.
- Native conversation priority: the established 24-message Chinese fixture remains intact with default settings, empty enabled cards and populated default cards. This measures context preservation, not model intelligence.
- Private/disabled/excluded conversations, current/shared/specific group selection, other-group exclusion, adapter/bot isolation, numeric IDs, cross-group opt-in and revocation.
- Card revision conflicts, concurrent updates, no-op/clear behavior, expiry and data preservation when disabled. Personal/bot cards intentionally cross enabled groups independently of history permissions; group cards remain current-group-only.
- Incoming duplicate suppression, persistence and migrations, local timestamps/old UTC preservation, local date filtering and simulated 23/25-hour DST calendar days.
- Poke sender/target direction, absent target handling and actual-send observations.
- LLM reply recording, generated/sent distinction, streamed sends and response reconciliation, wrapper replacement, mutations, failures, reasoning-field exclusion and private-event filters.
- Keyword/semantic retrieval, non-exact fake-vector matches, timeout/failure fallback, provider identity, backfill, cancellation and exact source scope before ranking.
- Original-history snapshots before outgoing trimming; snapshot/storage failure behavior; atomic tool exchanges and bounded excerpts without modifying source history.

Static release verification checks Python 3.10 syntax, the installed AstrBot docstring parser's recognition of all nine tool signatures, the 43 Chinese configuration fields, metadata/authorship, local source interface names, relative documentation links and empty extra-package requirements. Separate offline checks execute the installed cm command matcher and ProviderRequest.assemble_context method on synthetic requests. They verify the wake/command boundaries, hook order and native-manager interfaces, and that fresh profiles exclude old native history/cards: recent records and all three cards appear in the final user-message content in both languages. It does not start AstrBot or contact a provider. The ZIP is byte-compared with packaged source and excludes caches and databases.

## What these checks do not establish

The offline checks cover a local AstrBot version. The synthetic provider trials sample individual model decisions. Actual QQ delivery, long-running group conversations and behavior across model providers still require deployment testing. AstrBot/provider window limits and tool-loop settings still apply. Schema mode and model support can affect what tool metadata the model sees.

## Deployment comparison

1. Stop AstrBot and back up all AstrBot data, the complete plugin data directory and configuration. Install v1.13.0, preserving existing memory.sqlite3; it remains the default profile. Archives automatically migrate to schema 7 when opened; the catalogue remains schema 1. Preserve a complete pre-upgrade backup for rollback to older versions. Avoid toggling AstrBot's group-memory enhancement during comparison.
2. From an enabled group, use the configured wake prefix (for example /cm list) as an AstrBot administrator. Confirm a normal member cannot create, rename, switch or delete profiles, and commands do not become memory/model messages.
3. Start with recognizable native history and cards in default, then run cm new. Note the generated ID. The next request should have fresh native history and empty profile cards; old archived evidence should not appear in its searches.
4. From another enabled group, check cm list shows the same active ID. Personal/bot cards can continue across groups within that profile; group cards and history permissions keep their original scopes.
5. Rename the profile with cm rename <ID> <name>, switch by its name, and switch back to default. The original archive/cards and associated native conversation should resume. Profiles do not create or edit persona definitions; check the effective persona under AstrBot's own session/conversation/default rules.
6. Use AstrBot new inside one profile, then switch away and back. The new native conversation should remain associated with that profile while its long-term memory remains available.
7. Enable access/automatic loading for global and group cards. Temporarily set their intervals to 2 and 3; check first-request loading, then global loads at requests 3/5/7 and group loads at 4/7 after complete replies. Switch a single interval off to verify every-request loading. Auto-off should still allow tool reads. Restore the default 10-round intervals afterward. Reload/restart and switch profiles away/back to verify counters persist; another group/new AstrBot conversation gets its own initial load. Recent-message loading and the personal interval remain independent.
8. For a disposable inactive profile, run cm del <ID>, read the confirmation, then cm del <ID> confirm. Verify its archive/cards and tracked native conversations disappear while default and unrelated profiles remain intact. Retry the same confirmed ID if cleanup reports failure.
9. With a slow model on the deployment machine, switch profiles while an older reply is pending. Its eventual reply should remain archived under its original profile, and new-profile requests should never read it. Existing requests' memory tools should report a profile change.
10. Inspect optional debug logs and model request traces in both Chinese/English modes. Other plugins, AstrBot group-memory enhancement and external sources remain independently managed; also check provider windows and tool support.

Assess relevance, depth, natural continuity and unnecessary tool use using matched examples. Reports from earlier releases are not proof of v1.13.0 live behavior. Installation and backup guidance: [English](README.md) / [中文](README_zh.md).
