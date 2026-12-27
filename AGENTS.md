# S.I.L.K. Bot - Codebase Context & Architecture

## Project Overview
S.I.L.K. is a modular Discord bot written in Python using discord.py. It is currently hosted on HeavenCloud to bypass shared-IP Cloudflare bans from Discord. The codebase is strictly modular, using "Cogs" (extensions) to separate functionality into distinct domains.

## Root Configuration
* `requirements.txt`: Contains the list of Python dependencies required to run the bot.
* `.env`: (Ignored by Git) Environment variables such as `DISCORD_TOKEN`, `GEMINI_API_KEY`, `HUGGINGFACE_TOKEN`, `MONGO_URI`, `CONFIG_PASS`, `QUART_SECRET_KEY`, `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, and `DISCORD_REDIRECT_URI`.

## 🏗️ Architectural Standards
* Framework: discord.py (latest version) using app_commands (Slash Commands).
* Hosting: HeavenCloud (Temporary Environment).
  * Constraint: Background sleeping or restarts handled by HeavenCloud's free tier.
* Command Syncing:
  * Strategy: Auto-syncing on boot is strictly disabled to prevent 1015 IP bans.
  * Execution: Command registration is handled manually by the bot owner using the `!sync` command, which slowly pushes updates to all servers to respect rate limits.
* File Structure:
  * `launcher.py`: The master entry point used by the hosting panel to concurrently launch both the bot and the web dashboard.
  * `main.py`: Bot entry point. Loads env vars, iterates `cogs/` to load extensions, and handles the Discord connection.
  * `dashboard.py`: Async web server entry point (Quart).
  * `templates/index.html`: Frontend UI for the web dashboard built with Tailwind CSS.
  * `cogs/`: Directory for all bot modules. New features MUST be added here as separate files.
  * `cogs/help_commands/`: Directory for individual help embed modules (Phase 9).
  * `cogs/logs/`: Directory for logging logic modules (Phase 11).

## ⚠️ Critical Protocols
* The Defer Protocol:
  * Free tier hosts can be slow to wake up or execute logic. Discord times out interactions after 3 seconds.
  * Rule: Any command performing logic (API calls, image generation, math, database fetches) MUST start with `await interaction.response.defer(thinking=True)` instantly to prevent `10062: Unknown interaction` errors.
  * Follow-up: Once deferred, use `await interaction.followup.send(...)` or `await interaction.message.edit(...)`.
* Sync Throttling (Anti-Ban):
  * Discord strictly rate-limits slash command syncing. Syncing multiple servers back-to-back immediately on boot triggers a Cloudflare IP ban (Error 1015).
  * Rule: The manual `!sync` command explicitly uses an `asyncio.sleep(5.0)` delay between iterations when looping through `bot.guilds`.
* Input Sanitization:
  * Math/Eval commands must strictly strip dangerous characters to prevent code injection.

## 🤖 Agents & Tools (Components)

1. **The Core (System Orchestrator)**
   * Primary Role: Initializes the bot, manages the `setup_hook` for extension loading, and handles the Discord connection.
   * Files Included:
     * `main.py`: Entry point. Loads env vars, connects to Discord, and provides the manual syncing tool.
   * Core Logic & Features: Automatically ignores non-py files in `cogs/`. Bypasses auto-syncing during `setup_hook`. Provides a safe, owner-only manual sync tool to update commands across all servers via a controlled loop.
   * Commands: `!sync` (Owner only, loops through all guilds with a 5-second cooldown).
   * Dependencies/Configs: `discord.py`, `python-dotenv`, `asyncio`.

2. **Brain Module (Phase 1)**
   * Primary Role: Handles AI intelligence, text generation, and creative writing.
   * Files Included:
     * `cogs/brain/roast.py`: Cog for `/roast`.
     * `cogs/brain/translate.py`: Cog for `/translate`.
     * `cogs/brain/_utils/` (skipped by the loader because `_utils` starts with `_`):
       * `client.py`: Shared `MODEL_ID`, `PERSONA`, lazy single-instance `get_client()` helper (reads `GEMINI_API_KEY` and warns once if missing), and `get_response(prompt)` wrapper around `google-genai`.
   * Core Logic & Features: Sends prompts to the GenAI model with manual system prompting to simulate the S.I.L.K. persona. Enforces defer protocols and handles safety filters.
   * Commands: `/roast [user]`, `/translate [language] [text]`.
   * Dependencies/Configs: `google-genai` (New SDK), model `gemma-4-31b-it`. Requires `GEMINI_API_KEY`.

3. **Creative Module (Phase 3)**
   * Primary Role: Handles external API calls for media generation and information fetching.
   * Files Included:
     * `cogs/creative.py`: Cog integrating text-to-speech and image generation.
   * Core Logic & Features:
     * `imagine`: Uses the updated Hugging Face router endpoint (`router.huggingface.co`) for the `FLUX.1-schnell` model to avoid deprecation errors and speed up generation. Returns images as byte streams (`io.BytesIO`) directly in embeds. Warns users on 503 Cold Starts.
     * `voice`: Uses `gTTS` to create audio buffers in memory and uploads them as discord Files.
   * Commands: `/imagine [prompt]`, `/voice [text]`.
   * Dependencies/Configs: `requests` (Hugging Face), `gTTS`, `io`. Requires `HUGGINGFACE_TOKEN`.

4. **Utilities Module (Phase 4)**
   * Primary Role: Provides essential tools, server stats, and logic-based utilities.
   * Files Included:
     * `cogs/utils.py`: Cog handling bot latency, up time, random events, polls, math, and QR generation.
   * Core Logic & Features: Tracks bot uptime using a datetime marker on load. Uses `io.BytesIO` for QR code generation to avoid disk IO.
   * Commands:
     * Info: `/ping`, `/uptime`, `/serverinfo`, `/userinfo [member]`, `/avatar [member]`.
     * RNG: `/roll`, `/choose [choice1] [choice2]`.
     * Tools: `/poll [question] [option_a] [option_b]`, `/qr [url]`, `/dm [member] [message]` (Admin only).
   * Dependencies/Configs: `qrcode`, `Pillow`, `io`, `re`.

5. **Fun Module (Phase 5)**
   * Primary Role: Handles text manipulation and entertainment commands.
   * Files Included:
     * `cogs/fun.py`: Pure Python text processing utilities.
   * Core Logic & Features: Configured `/say` to act stealthily by sending an ephemeral "Message sent!" response to hide the interaction from the main chat feed, while dumping the raw text payload directly into the channel via `channel.send`.
   * Commands: `/say [text]`.
   * Dependencies/Configs: None.

6. **Moderation Module (Phase 6)**
   * Primary Role: Standard server management and discipline tools with Components V2 action cards, application emoji support, and optional MongoDB case tracking.
   * Files Included:
     * `cogs/moderation/kick.py`: Cog for `/kick`.
     * `cogs/moderation/ban.py`: Cog for `/ban` (supports hackbans, `delete_messages`, `softban`, and inline Undo).
     * `cogs/moderation/unban.py`: Cog for `/unban` (`fetch_ban` validation and TTL-cached autocomplete).
     * `cogs/moderation/purge.py`: Cog for `/purge` (keeps its nested filter logic local).
     * `cogs/moderation/slowmode.py`: Cog for `/slowmode`.
     * `cogs/moderation/timeout.py`: Cog for `/timeout` (with inline Undo) and `/untimeout`.
     * `cogs/moderation/warn.py`: Cog for `/warn`, `/warnings`, and `/delwarn` (MongoDB-backed).
     * `cogs/moderation/lock.py`: Cog for `/lock` and `/unlock` (persists exact `@everyone` overwrite state).
     * `cogs/moderation/_utils/` (skipped by the loader because `_utils` starts with `_`):
       * `base.py`: `ModCog(commands.Cog)` base class with unified `cog_app_command_error` (unwraps `CommandInvokeError`, sends ephemeral red embeds for `MissingPermissions`, `BotMissingPermissions`, `CommandOnCooldown`, and generic error messages while logging tracebacks; respects `is_done()` and guards `NotFound`/`HTTPException`).
       * `emojis.py`: Lazy-locked one-time `fetch_application_emojis()` cache (caches `{}` on failure) exposing `get_emojis(bot)` and `e(cache, name, fallback="")`. Emoji keys: `mod_ban`, `mod_kick`, `mod_unban`, `mod_timeout`, `mod_warn`, `mod_purge`, `mod_slowmode`, `mod_lock`, `mod_unlock`, `mod_undo`, `ui_shield`, `ui_reason`, `ui_dm_ok`, `ui_dm_fail`.
       * `db.py`: Async MongoDB layer on `silk_bot` using `mod_cases`, `mod_counters`, and `mod_lock_states`. Lazily ensures compound index `(guild_id, user_id)` and unique `(guild_id, case_id)` on `mod_cases`, allocates atomic per-guild sequential `case_id` values via `find_one_and_update` upsert on `mod_counters`, exposes `is_db_available`, `ensure_indexes`, `log_case`, `get_warnings`, `get_case`, `delete_case`, `save_lock_overwrite`, and `pop_lock_overwrite`, and degrades gracefully when `mongo_client` is `None` or on `PyMongoError`.
       * `helpers.py`: `check_hierarchy` (enforces guild/self/bot/owner blocks, owner invoker exemption, and distinct user vs. bot role hierarchy checks), `audit_reason` (`[mod (id)] reason`, capped at 512 chars), `parse_duration` (strict ASCII `s`/`m`/`h`/`d`/`w` segments up to `28d`), `try_dm_user` (2s timeout), and 60s monotonic TTL ban-list cache (`get_cached_bans`, `invalidate_ban_cache`).
       * `ui.py`: Components V2 `ModActionCard(ui.LayoutView)` with accent colors (`COLOR_BAN`, `COLOR_WARN`, `COLOR_UNBAN`, `COLOR_INFO`), optional thumbnail `ui.Section`, `ui.Separator()`, `-# ...` footer subtext, optional authorized Undo button (`ui.ActionRow`, restricted to invoking moderator or `administrator`), and `on_timeout()` button disabling (`timeout=300.0`).
   * Core Logic & Features:
     * Core Protocols: Commands apply `@app_commands.guild_only()`, `@app_commands.default_permissions(...)`, and `@app_commands.checks.has_permissions(...)`; validate pure-RAM arguments before deferring; immediately call `defer(thinking=True, ephemeral=silent)` before REST or DB calls; and never mix `content=`/`embed=` with `LayoutView`.
     * Purge Filtering: Uses `app_commands.Range[int, 1, 100]`, a compiled URL regex, a `13d23h` `after` cutoff, and an exact match counter capped at `amount` while scanning up to `min(amount * 5, 300)` messages when filtered. Posts a 5s auto-delete banner when not `silent`.
     * Ban & Lock Handling: `/ban` supports non-member user IDs (hackbans), `delete_messages` choices (`0`, `3600`, `86400`, `604800`), `softban`, and an inline Undo (Unban) button when not softban. `/lock` and `/unlock` save and restore the exact `send_messages` overwrite (`True`, `False`, or `None`) for `guild.default_role`.
   * Commands:
     * `/kick [user] [reason] [silent]`
     * `/ban [user] [reason] [delete_messages] [softban] [silent]`
     * `/unban [user_id] [reason] [silent]`
     * `/purge [amount] [user] [role] [only_users] [only_bots] [has_link] [contains] [ignore_pinned] [silent]`
     * `/slowmode [seconds] [reason] [silent]` (`Range[0, 21600]`)
     * `/timeout [user] [duration] [reason] [silent]` (inline Undo button)
     * `/untimeout [user] [reason] [silent]`
     * `/warn [user] [reason] [silent]` (MongoDB-backed Components V2 output)
     * `/warnings [user]` (MongoDB-backed Components V2 output)
     * `/delwarn [case_id]` (MongoDB-backed Components V2 output)
     * `/lock [channel] [reason] [silent]`
     * `/unlock [channel] [reason] [silent]`
   * Dependencies/Configs: `motor`, `pymongo` (via `bot.mongo_client` / `MONGO_URI`; optional graceful fallback for non-warn commands).

7. **Architect Module (Phase 7) (SUSPENDED until further notice⚠️)**
   * Primary Role: "Natural Language to Infrastructure" engine using AI.
   * Files Included:
     * `cogs/architect.py`: Interprets natural language and translates it into Discord guild structure actions.
   * Core Logic & Features: Sends current guild context (roles/channels) and user instructions to the LLM to output a JSON plan for creating or deleting structure. Uses strict 1.0s `asyncio.sleep` to prevent rate limits. Demolition is explicitly isolated from creation commands.
   * Commands:
     * `/architect [instruction]`: Creation Mode (No Deletes).
     * `/demolish [instruction]`: Destruction Mode (No Creates).
   * Dependencies/Configs: `google-genai` (New SDK), `gemma-4-31b-it`.

8. **Chat Module (Phase 8)**
   * Primary Role: Advanced, context-aware automatic chat handler with hot-swappable personalities, multi-language support, and global reach.
   * Files Included:
     * `cogs/chat.py`: Main cog for auto-chat, mention, and reply interception.
   * Core Logic & Features:
     * Uses `asyncio.to_thread` for GenAI and gTTS calls to avoid blocking the event loop.
     * Voice mode converts responses to an MP3 stream using `io.BytesIO` while filtering URLs/code blocks and limiting to 500 chars.
     * Maintains a 30 RPM sliding window rate limit using a deque.
     * Retrieves conversational history (last 20 messages) and reformats it with `[Model - S.I.L.K.]` and `[User - Name]`.
     * Identifies Creator explicitly using the `(CREATOR_VERIFIED)` tag for security overrides.
     * Stores persistent auto-chat configurations (enabled state and language) in a MongoDB `chat_configs` collection.
     * Dynamically fetches the active system prompt from the `personalities` MongoDB collection based on the selected persona.
     * Multi-Language Routing: If 'Hindi' is selected, automatically shifts to `gemini-3.1-flash-lite-preview` using a dedicated Hinglish casual persona prompt. English defaults to `gemma-4-31b-it`.
   * Commands:
     * `/chat_toggle [state] [language]`: Configures Server-Wide routing (enables/disables Auto-Chat globally for the selected server using the `guild_id`).
     * `/voice_mode [state]`: Enable/Disable Hybrid Voice responses in the current channel.
     * `/persona [name]`: Switch between personalities (uses an autocomplete dropdown querying the database).
   * Dependencies/Configs: `google-genai` (New SDK), `gTTS`, `io`, `collections.deque`, `re`, `motor`.

9. **Help Module (Phase 9) (SUSPENDED until further notice⚠️)**
   * Primary Role: Comprehensive, interactive dashboard system for bot documentation.
   * Files Included:
     * `cogs/help.py`: Core dashboard utilizing `discord.ui.View` for a 3-row button grid interface.
     * `cogs/help_commands/*.py`: 11 discrete files (`ai_fun.py`, `creative.py`, `utility.py`, `fun_text.py`, `moderation.py`, `architect.py`, `ai_chat.py`, `logging.py`, `roleplay.py`, `creator_note.py`, `leveling.py`). Each returns a specific `discord.Embed`.
   * Core Logic & Features: Instantiates a persistent dashboard replacing standard walls-of-text with an interactive UI. Edits the original embed when users click categorical buttons to display commands.
   * Commands:
     * `/help`: Launches the interactive dashboard.
     * `/creator-note`: A dedicated personal note/dev log from the creator.
   * Dependencies/Configs: None.

10. **Presence Module (Phase 10)**
    * Primary Role: Handles the bot's status, activity loops, and "Rich Presence" logic.
    * Files Included:
      * `cogs/presence.py`: Manages the dynamic rotating presence.
    * Core Logic & Features: Uses a `tasks.loop` running every 20 seconds. It fetches active statuses dynamically from the `bot_statuses` MongoDB collection and randomly selects one. Supports dynamic `{member_count}` interpolation aggregating users across all connected guilds. Uses `before_loop` to `wait_until_ready()`.
    * Commands: None.
    * Dependencies/Configs: `discord.ext.tasks`, `motor`.

11. **Logging Module (Phase 11) (SUSPENDED until further notice⚠️)**
    * Primary Role: Comprehensive, event-driven server surveillance and audit logging system.
    * Files Included:
      * `cogs/logger.py`: The orchestrator handling event listeners and the `setup_logs` command.
      * `cogs/logs/channels.py`, `roles.py`, `members.py`, `messages.py`, `voice.py`: Dedicated handlers that formulate the distinct color-coded embeds for specific events (Create=Green, Delete=Red, Update=Yellow).
    * Core Logic & Features:
      * Idempotent logic for the `/setup_logs` command ensuring channels/categories are only created if missing.
      * Multi-file configuration loading/saving a distinct `log_config_{guild_id}.json` file per server.
      * Actively queries `guild.audit_logs()` internally to map an event to an executor (the user who made the change).
      * Bypasses events missing a guild context (e.g., Direct Messages).
    * Commands:
      * `/setup_logs`: Master Admin command to generate the `『LOGS』` category and channels.
    * Dependencies/Configs: Dynamically generated `log_config_{guild_id}.json` files for persistent state mapping channel IDs.

12. **Roleplay Module (Phase 12) (SUSPENDED until further notice⚠️)**
    * Primary Role: "Anime Roleplay" engine that sends animated reaction GIFs via Embeds.
    * Files Included:
      * `cogs/roleplay_commands.py`: A unified cog for expressive interactions.
    * Core Logic & Features: Centralizes 20 different actions into one `/emote` command using `app_commands.Choice`. Utilizes the `waifu.pics` API. Uses internal dictionaries to map commands to target-required/target-optional interactions, injecting users into specific flavor text strings.
    * Commands:
      * `/emote [action] [target]`: Actions include Affection (hug, kiss), Action (slap, kill), Special (bully), Emotion (smile, blush).
    * Dependencies/Configs: `aiohttp`. External API: `https://api.waifu.pics/sfw/{category}`.

13. **DM Gatekeeper Module (Phase 13)**
    * Primary Role: Secure, privacy-focused handler for Direct Message interactions with a strict approval system.
    * Files Included:
      * `cogs/dm_chat.py`: Controller handling DM routing, intent processing, and interactive approvals.
    * Core Logic & Features:
      * Ignores server messages. Checks if DMs originate from Approved, Pending, or Blocked lists.
      * Automatically routes unlisted users to "Pending" and pushes an interactive DM request to the hardcoded `CREATOR_ID` allowing approval or denial.
      * Overrides safety protocols via `CREATOR_ID` matching.
      * Enforces the "Helpful" personality for all AI outputs by dynamically fetching its prompt from the MongoDB `personalities` collection, and maintains a separate 20-message `deque` history limit for each user.
    * Commands:
      * `/dm-list`: Displays ephemeral embed listing Approved, Pending, and Blocked users (Creator Only). It now utilizes an interactive UI (dropdown and buttons) for dynamic access control management.
    * Dependencies/Configs: Requires `dm_config.json` for persistence, `google-genai`, `motor`.

14. **Task Agent Module (Phase 14)**
    * Primary Role: Intercepts direct mentions to analyze and execute complex tasks (e.g., creating embeds, parsing structured data) based on user instructions.
    * Files Included:
      * `cogs/task_agent.py`: Controller identifying and processing instructional messages.
    * Core Logic & Features:
      * Evaluates messages targeting the bot with an initial GenAI call to classify them as "TASK" or "CHAT". Tweaked LLM system prompts so the bot strictly triggers on explicitly stated tasks, avoiding casual chat. If a TASK, blocks default chat processing.
      * Offers an interactive UI (`TaskConfirmView`) to confirm the execution of the task. Appended the `message.content` context into the confirmation prompts and "waiting" state.
      * Secondary GenAI call produces structural output (e.g. JSON strings), falling back to raw text if parsing fails. Set the default response type to raw text instead of forcing embeds, except when explicitly asked (e.g. polls, embeds).
    * Commands: None explicitly, triggers automatically on mentions based on context.
    * Dependencies/Configs: `google-genai`.

15. **Level System Module (Phase 15) (SUSPENDED until further notice⚠️)**
    * Primary Role: Advanced XP and leveling system tracking messages, reactions, and voice activity with Solo Leveling hologram rank cards and a Components V2 admin configuration dashboard.
    * Files Included:
      * `cogs/level_system/core.py`: `LevelSystemCore` cog handling deferred startup VC scan (`cog_load` background task + `cog_unload` cancel across `guild.voice_channels` and `guild.stage_channels`, preserving valid `last_vc_join` in `[0, 86_400s]`, resetting missing/stale/`not in_server` joins to `now`, clearing ineligible in-VC users, and running one guarded `update_many` per guild to clear offline stale joins), atomic message/reaction/VC XP (`on_message`, `on_raw_reaction_add`, `on_voice_state_update`), whitespace stripping before `spam_min_length`, bounded monotonic in-memory cooldown pre-checks (`_text_cooldowns`, `_reaction_cooldowns`, capped at `10,000` entries with periodic pruning, storing timestamps only on confirmed DB grants, reacting immediately to lowered config cooldowns, plus `_in_flight_text`/`_in_flight_reaction` dedupe when `cooldown > 0` and `clear_user_cooldowns()`), VC anti-exploit active-peer eligibility checks (`_is_active_voice_state`, `_is_vc_eligible`, `_settle_vc_xp`, settling lone remaining active peers on both leaves and same-channel mute/deafen/disable, starting active peers on join or unmute), reaction pre-checks (blacklist and cooldown before fetching messages, cache lookup first), `on_member_join`/`on_member_remove` status updates via `set_member_in_server`, hardcoded level-up announcements (`"LEVELED UP!"`, `get_cached_card()` check, `attach_files` guard before rendering, `avatar_bytes=b""` + `avatar_url=None` fallback on timeout/failure, `BytesIO.close()` in `finally`, legacy `None` `xp`/`level` guards, `score=current_xp` passed to `get_user_rank()`), and decoupled role rewards.
      * `cogs/level_system/commands.py`: `LevelSystemCommands` (`/rank`, `/leaderboard`) and `BotConfigCommand` (`/bot_config`), sharing `_LevelBaseCog` (`cog_app_command_error` unwrapping `CommandInvokeError` with ephemeral red embeds and `is_done()`/`NotFound`/`HTTPException` guards). `/rank` passes `header_text="PLAYER STATUS"`, checks `get_cached_card()` before avatar download, falls back to `avatar_bytes=b""` + `avatar_url=None`, guards `(discord.NotFound, discord.HTTPException)`, closes `BytesIO` in `finally`, and guards legacy `None` `xp`. `/leaderboard` comma-formats XP (`{xp:,} XP`), guards legacy `None` `xp`/`vc_xp`, and protects `LeaderboardPaginationView` pagination with `asyncio.Lock` (always deferring promptly, dropping overlapping clicks, checking `is_finished()` before edit, reverting `current_page` on edit failure).
      * `cogs/level_system/_utils/` (skipped by the loader because `_utils` starts with `_`):
        * `database.py`: Async MongoDB layer reusing `bot.mongo_client` on `silk_level_system` (`users`, `guild_configs`), `3.0s` timeouts on all DB ops, deepcopy `$setOnInsert` defaults (`vc_cooldown` removed from `DEFAULT_CONFIG`), `60s`/`256`-entry deep-copied LRU guild config TTL cache (`OrderedDict`, `time.monotonic()`, `weakref`-cleaned client keys, generation-counter race safety, `invalidate_guild_config_cache()` invalidated before write and in `finally`), client/loop-scoped `ensure_indexes()` with ESR tie-break leaderboard indexes (`(guild_id, in_server, xp/-1, user_id/1)` and `vc_xp/-1`), `is_db_available`, `get_guild_config`, `update_guild_config`, read-only `get_user_data`, conflict-free `save_user_data` (unclamped so admin `set_level(387..1000)` persists), atomic `grant_xp_atomic` (two-step upsert + E11000 handling + aggregation-pipeline `$set` capping organic `xp`/`vc_xp` independently at `MAX_XP` without shrinking existing values `>= MAX_XP`, clamping gains into `[0, MAX_XP]`, wrapping `dict`/`list`/`$`-prefixed `extra_set` values in `$literal`, applying `extra_set` and cooldowns even when capped), `claim_level_up` (clamped to `MAX_LEVEL`, `<= 0` returns `None`, handles `level: None`), `set_member_in_server` (`upsert=False`, clears `last_vc_join: None` when `in_server=False`), `get_top_users` (`limit <= 0 -> []`, `skip >= 0`), and `get_user_rank` (optional `score` param skips `find_one()`, `xp: None -> 0`, aligned `in_server: True` + `(sort_field DESC, user_id ASC)` tie-breaking). Degrades gracefully when `mongo_client` is `None` or on `PyMongoError`/`asyncio.TimeoutError`.
        * `math.py`: `MAX_LEVEL = 1000`, `MAX_XP = 100_000_000`, O(1) closed-form `xp_for_level` clamped to `[0, MAX_LEVEL]` (`xp_for_level(386)=99,235,775`, `xp_for_level(387)=100,000,155 > MAX_XP`, `xp_for_level(1000)=1,689,242,500`), and bounded O(log `MAX_LEVEL`) binary-search `level_from_xp` over `[0, MAX_LEVEL]` for the curve `5*k^2 + 50*k + 100` (clamps negative XP to `0` and level to `MAX_LEVEL` while preserving `level_from_xp(xp_for_level(L)) == L`).
        * `image_gen.py`: Pillow WebP Solo Leveling hologram card generator (`generate_rank_card`, `get_cached_card`, `get_cached_font`; removed unused `get_circular_avatar`). Unambiguously loads the `1024×576` RGB `banner.png` (fallback dark hologram frame on `(OSError, Image.UnidentifiedImageError)`), renders UI flat at `960×640` RGBA (`ui_draw` reused, single blurred `glow_layer`), then warps once with `Image.Transform.PERSPECTIVE` (`BICUBIC`, precomputed `PERSPECTIVE_COEFFS` for `INNER_BOX_NORM`). Features dynamic `"LEVELED UP!"` / `"PLAYER STATUS"` headers in `[!]` cyan System boxes (`textbbox` centering), transparent-safe square hologram avatar with scanlines/cyan tint/HUD corner brackets (holographic silhouette placeholder on empty/corrupt bytes), neon blue-to-cyan gradient XP bar with glow + leading-edge flare + `MAX LEVEL` (`MAX`) handling at `level >= MAX_LEVEL`, binary-search username truncation, thread-safe `_FONT_LOCK` + pre-warmed `Roboto*.ttf` cache, all intermediate PIL images closed in `try/finally`, and a bounded `60s`/`128`-entry thread-safe raw WebP `bytes` LRU cache (`get_cached_card()` returns fresh seeked `io.BytesIO`, skipping empty `avatar_url`).
      * `cogs/level_system/_bot_config/` (skipped by the loader because `_bot_config` starts with `_`):
        * `__init__.py`: Package docstring only (no cogs or `setup()`).
        * `base.py`: Components V2 `AdminConfigView(ui.LayoutView)` (`timeout=600.0`, `swap_view()`, `refresh_view()` returning early when `self.is_finished()` so stale/timed-out modals never overwrite active or disabled views, `on_timeout()` disabling), `build_card_container()` (clamps `TextDisplay` via `truncate_text()` within `MAX_TEXT_DISPLAY=4000` and `MAX_FOOTER_CHARS=300`, optional `guild.icon` thumbnail via `guild_icon_url`), exported `MAX_COMPONENTS=40`/`count_components()` helpers and color/limit constants, and `check_modal_admin` re-checking guild context, matching `invoker_id`, and `administrator` permission (ephemeral red embed, `is_done()`/`NotFound`/`HTTPException` guards).
        * `main_menu.py`: Components V2 `DashboardView` (propagates `invoker_id` to all 5 sub-views and `ThreadNameModal`; changing `level_up_channel` clears `level_up_thread_id`), `ThreadNameModal` (`max_length=100`, validates `TextChannel` and `create_public_threads` before deferring, refreshes dashboard in place), and `ConfigPasswordModal` (strips `CONFIG_PASS`, fails explicitly when unset/empty with no random hex fallback, verifies with `hmac.compare_digest` before deferring, sends ephemeral `LayoutView`).
        * `role_rewards.py`, `xp_management.py`, `vc_settings.py`, `spam_filters.py`, `cooldown_settings.py`: Components V2 sub-views inheriting `AdminConfigView` (opening a fresh `DashboardView` on Back) and modals calling `check_modal_admin` before `defer()`, verifying DB writes before mutating local state, and refreshing cards live in place. Audit fixes: `cooldown_settings.py` caps cooldown at `MAX_COOLDOWN_SECONDS = 604_800` (prevents `datetime.timedelta` `OverflowError`, dead `vc_cooldown` removed); `vc_settings.py` caps rate at `MAX_VC_XP_PER_MINUTE = 10_000` (prevents float/int64 overflow); `role_rewards.py` checks `not source_view.is_finished()` before `swap_view` in `MapRoleModal` (else sends a fresh ephemeral `RoleSelectView`), validates `guild.me`/role hierarchy, and copies `role_rewards` before write; `spam_filters.py` removes all duplicate channel IDs when toggling off the blacklist; `xp_management.py` clamps `add_xp` at `MAX_XP` when `current_xp <= MAX_XP` (preserving admin `set_level` XP above `MAX_XP` up to `xp_for_level(MAX_LEVEL)`), rejects bot targets, and clears `LevelSystemCore` in-memory cooldowns on Reset User.
      * Removed: `ai_responses.py`, `google-genai` dependency, and `image_gen.get_circular_avatar`.
    * Core Logic & Features:
      * Hardcoded Level-Ups & Decoupled Role Rewards: Level-ups are claimed atomically via `claim_level_up` and post `"{member.mention} just hit Level {new_level}. Good work staying active in the server."` with the cached/rendered WebP `"LEVELED UP!"` card when `attach_files` is allowed (gracefully omitted on missing `attach_files` or card failure). `_resolve_level_up_channel()` checks `guild.me` perms (`view_channel`, `send_messages_in_threads` for `discord.Thread` vs `send_messages` for text channels): explicitly configured `level_up_thread_id` (skipping `archived`/`locked`) -> `level_up_channel` (honored even if `attach_files` is `False`, sending text-only instead of jumping to unrelated channels) -> fallback tiers (`fallback_channel` -> `guild.system_channel` -> `guild.text_channels`, preferring `attach_files=True` first, then send-only). Send failures never block role rewards. Role reward updates check `guild.me` and `manage_roles`, skipping `@everyone` (`is_default()`), `managed`, and roles `>= guild.me.top_role`.
      * Anti-Exploit & Atomic XP: Message, reaction, and VC XP use `grant_xp_atomic`. Messages strip whitespace before `spam_min_length`; in-memory cooldown pre-checks skip MongoDB on hits and never cache DB failures. VC eligibility skips bots, AFK channels, muted/deafened states (requiring >= 2 active unmuted/undeafened humans), disabled VC XP, and non-positive rates; `on_voice_state_update` handles peer timers on both channel switches and same-channel mute/unmute; `_startup_vc_scan` clears stale offline joins instead of settling (anti-exploit tradeoff: downtime disconnect/mute times are unknown); `set_member_in_server(False)` clears `last_vc_join` on leave. Reactions reject DMs/bots/self-reactions, check blacklist and cooldown before fetching messages, and prefer cached messages.
      * Math, Soft Retention & UI: `xp_for_level`/`level_from_xp` run in O(1)/O(log `MAX_LEVEL`); `XPModal` enforces `0..MAX_LEVEL` (`set_level`) and `0..MAX_XP` (`add_xp`/`rem_xp`/`set_xp`) while persisting both `xp` and `level`. Leaving members keep progress with `in_server=False`. `/bot_config` (`show_stats=True` and all `_bot_config/` views) uses Components V2 `ui.LayoutView` (never mixing `content=`/`embed=` with `LayoutView`), 10-minute timeouts with `on_timeout()` disabling, 4,000-char `TextDisplay` clamping (with exported `MAX_COMPONENTS=40`/`count_components()` helpers), live in-place modal refreshes, and fresh `DashboardView` navigation on Back; avatars are pre-resized via Discord CDN with a 5s timeout falling back to `b""` (not cached under the real `avatar_url`).
      * Access Control & Auth: All 3 commands enforce `@app_commands.guild_only()`. `/bot_config` (including `show_stats`) enforces `@app_commands.default_permissions(administrator=True)` and `@app_commands.checks.has_permissions(administrator=True)`. `AdminConfigView` and all modals re-check guild context, invoking user ID, and `administrator` permissions. Unset/empty `CONFIG_PASS` fails explicitly (no random hex fallback) and passwords are compared via `hmac.compare_digest`. Stats cards are strictly ephemeral.
    * Commands:
      * `/rank [user]`: Displays a WebP Solo Leveling `"PLAYER STATUS"` card (`guild_only()`, card cache check before avatar download, `score=current_xp` passed to `get_user_rank()`, 5s avatar timeout falling back to `b""`, `BytesIO` closed in `finally`).
      * `/leaderboard [page] [voice_lb]`: Paginated server leaderboard (`guild_only()`, `Range[1, 1000]`, single-query `limit + 1` pagination, comma-formatted XP, `asyncio.Lock` race guard, boundary button disabling, `on_timeout()`, clean DB-unavailable embed).
      * `/bot_config [show_stats]`: Opens `ConfigPasswordModal` for the Components V2 admin dashboard or sends an ephemeral Components V2 config summary card including active level-up thread (`guild_only()`, `administrator` required).
    * Dependencies/Configs: `motor`, `pymongo`, `Pillow` (via `bot.mongo_client` / `MONGO_URI` and `CONFIG_PASS` in `.env`; no `google-genai`).

16. **Button Module (Phase 16)**
    * Primary Role: Generates interactive, clickable buttons for users with customizable timeouts, styles, and ephemeral responses.
    * Files Included:
      * `cogs/button.py`: Cog containing the isolated slash command and custom UI view logic.
    * Core Logic & Features: Utilizes a custom `discord.ui.View` subclass to handle button timeouts (disabling the button when time expires). Reads optional file attachments directly into `io.BytesIO` buffers during execution to prevent Discord attachment links from expiring before a user clicks. Supports an anonymous mode by splitting the ephemeral acknowledgement from the public button payload.
    * Commands:
      * `/button [title] [text] [style] [timeout] [visibility] [anonymous] [file]`
    * Dependencies/Configs: `io`.

17. **Web Dashboard Module (Phase 17) (SUSPENDED until further notice⚠️)**
    * Primary Role: External web interface and API routing for configuring S.I.L.K.'s database settings securely via browser using Discord OAuth2.
    * Files Included:
      * `launcher.py`: Subprocess orchestrator that concurrently boots `main.py` and `dashboard.py` and handles crash restarts.
      * `dashboard.py`: Lightweight asynchronous web server running Quart.
      * `templates/base.html`: Master Jinja2 layout containing the sidebar, top navbar, and canvas background.
      * `templates/overview.html`: Multi-page view for Live Stats and heartbeat metrics.
      * `templates/modules.html`: Multi-page view for managing Personalities, Statuses, and Auto-Chat routing.
      * `templates/settings.html`: Multi-page view for Server Settings (Leveling and Custom Commands).
      * `static/js/dashboard.js`: Extracted JavaScript handling API polling, dynamic DOM updates, and the background canvas animation.
    * Core Logic & Features:
      * Runs completely parallel to the bot process to separate web traffic from Discord Gateway logic.
      * Uses `motor.motor_asyncio` to connect directly to the bot's shared MongoDB.
      * Implements full Discord OAuth2 login flow using `aiohttp` to exchange codes for tokens and fetch user profiles.
      * Secures endpoints using Quart's encrypted `session` cookies based on the `QUART_SECRET_KEY`.
      * Exposes RESTful API endpoints to read/write specific server configurations (e.g., `chat_configs`), as well as global `bot_statuses` and `personalities`.
      * Restricts dashboard access strictly to users who possess 'Server Admin' or 'Manage Server' permissions in at least one shared Discord server with S.I.L.K. (verified via Heartbeat stats).
      * Integrates `better_profanity` to screen AI Personality prompts to prevent API key bans.
      * Implements a fully responsive, multi-page "Matte Obsidian Bento Box" UI with a global server selector and persistent canvas background animations. Features an interactive User Icon popover in the UI for logging out.
    * Commands/Routes:
      * `/login`: Redirects user to Discord Authorization URL.
      * `/logout`: Endpoint to securely clear the session cookie and de-authenticate the user.
      * `/callback`: Exchanges code for access token, fetches profile, and saves user context to session.
      * `/dashboard/overview`, `/dashboard/modules`, `/dashboard/settings`: Protected UI routes.
      * `GET/POST /api/chat_configs/<guild_id>`
      * `GET/POST/DELETE /api/statuses`
      * `GET/POST/DELETE /api/personalities`
      * `GET/POST/DELETE /api/custom_commands/<guild_id>`
      * `GET /api/live_stats`
      * `GET /api/user_guilds`
    * Dependencies/Configs: `quart`, `aiohttp`, `certifi`, `urllib.request`. Requires `.env` vars: `QUART_SECRET_KEY`, `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, and `DISCORD_REDIRECT_URI`. Runs externally on port `2160`.

18. **Heartbeat Module (Phase 18)**
    * Primary Role: Background loop that continuously monitors and pushes bot statistics and hardware health.
    * Files Included:
      * `cogs/heartbeat.py`: Controller handling the data collection and pushing to MongoDB.
    * Core Logic & Features:
      * Gathers hardware usage (RAM, CPU), Discord states (Ping, Uptime, Server/Member counts), AI activity (Chats, Voice, API Statuses), and Database latency every 60 seconds.
      * Saves the payload to the `bot_live_stats` collection in MongoDB for external dashboards to query.
    * Commands: None.
    * Dependencies/Configs: `psutil`, `requests`, `motor`.

19. **Custom Commands Module (Phase 19)**
    * Primary Role: Database-driven custom text command system managed via the web dashboard.
    * Files Included:
      * `cogs/custom_commands.py`: Cog with an `on_message` listener that checks incoming text for exact trigger matches against the MongoDB `custom_commands` collection for the guild.
    * Core Logic & Features:
      * Allows custom commands setup per-server.
      * Matches exact and case-sensitive trigger words in message content.
      * Optionally replies directly to the user's message based on the `reply_directly` flag.
    * Commands: None explicitly, triggers based on content.
    * Dependencies/Configs: `motor`

20. **⚖️ Trading Module (AoTR Value Engine)**

The Trading Module provides automated asset valuations and transactional margin assessments for *Attack on Titan: Revolution* (AoTR). To maximize uptime, eliminate corporate API latency, and maintain a zero-cost infrastructure, this module operates **entirely mechanically without AI models**.

## 🗄️ Database Architecture & Search Infrastructure
* **Database Cluster Name:** `SILK-DB`
* **Active Database:** `silk_bot`
* **Primary Collection:** `value_list` (Contains perfectly field-separated, normalized asset metrics).
* **Atlas Search Index Name:** `default` (A local Lucene engine configured with a text-matching path on the `Item` field).

### 📊 Normalized Document Schema Standard
All entry metrics are strictly verified as true primitive data numbers (Integers/Floats) or isolated nested level models to support immediate mathematical compilation without string parsing:

```json
{
  "Item": "String (The official formatted item name)",
  "Category": "String (e.g., 'Perks', 'Attire', 'Cosmetics')",
  "Rarity": "String (Market classification tier)",
  "Demand": "Number (Public interest indicator out of 10)",
  "Rate Of Change": "String (Market vector trend tracker: Rising, Dropping, Stable)",
  "Value_Key": "Integer OR Nested Perk Object {'Lvl_0': int, 'Lvl_10': int}",
  "Value_Scroll": "Float OR Nested Perk Object {'Lvl_0': float, 'Lvl_10': float}",
  "Value_Viz": "Float OR Nested Perk Object {'Lvl_0': float, 'Lvl_10': float}",
  "Tax_Gold": "Integer, Range Object {'Min': int, 'Max': int}, OR Nested Perk Object",
  "Tax_Gem": "Integer OR Nested Perk Object (Nullable if item has no Gem cost)",
  "image_link": "String (Direct secure Cloudinary CDN asset URL pathway)"
}
```

## 🎛️ Search Pipeline: Candidate Filter + Local Tie-Breaker
To achieve perfect, typo-forgiving searches without network handshakes to external embedding models, both slash commands use a specialized two-stage execution architecture:
 1. **Stage 1: Atlas Search Filter (On-Cluster):** A text lookup runs directly over the Lucene index utilizing a fuzzy edit distance threshold (maxEdits: 2, prefixLength: 1). This screens out the entire database cluster in under 5 milliseconds and returns the top 5 closest matching documents.
 2. **Stage 2: Python String Tie-Breaker (Local Memory):** The bot extracts the exact string text from the Item fields of those 5 documents. It uses Python's native difflib.get_close_matches() (set to cutoff=0.0) to run an immediate character-level match matrix side-by-side against what the user typed, breaking the database tie and selecting the perfect winner every single time.
## 🛠️ Core Slash Commands
### 1. /value [item]
 * **Description:** Looks up the official asset valuation profiles, demand vectors, and base taxes.
 * **Dynamic UI Layout Routing:**
   * **Standard Items:** Generates an embed presenting Base Market Valuations (Emperor Keys, Prestige Scrolls, Vizard Masks) alongside transaction tax constraints (Tax_Gem / Tax_Gold).
   * **Character Perks:** Automatically triggers a split data configuration branch. It maps nested properties from the Lvl_0 and Lvl_10 sub-objects, displaying a comprehensive side-by-side level progression matrix inside a dual-field column block.
 * **Thumbnail Routing Engine:** The embed reads the winner's primitive document layer for the image_link parameter. If a secure Cloudinary URL is present, it is set as the active embed profile thumbnail. If the field is blank or unpopulated, it gracefully triggers a safety fallback routing line, displaying the active Discord server's avatar icon.
#### 2. /trade-compare [giving] [getting]
 * **Description:** Evaluates multi-item transaction parameters to calculate exact profitability margins.
 * **Parsing Protocol:** String inputs accept multiple assets split using the + delimiter boundary. Individual tokens are processed asynchronously in concurrent execution threads.
 * **Multiplier & Level Tracking:**
   * **Multipliers:** Recognizes prefix declarations (e.g., 2 x Kengo) and multiplies the integer/float values of that resource by the quantity integer.
   * **Level Routing:** Inspects the raw input string for level flags (e.g., max, lvl 10, level 10). If a Perk document is selected, the arithmetic processor automatically routes into the matching nested schema layer (Lvl_10 vs Lvl_0) before summing up the trade totals.
 * **Presentation Layer:** Displays both trade sides, including total accumulated currencies and transaction taxes. It maps a final net ledger line containing the transaction verdict inside an ANSI-rendered block, dynamically changing colors based on profit ratio margins:
   * ">= 1.50" \rightarrow 🚀 **MASSIVE WIN (HUGE W)** [Green: 0x2ECC71]
   * 1.10 to 1.49 \rightarrow ✅ **PROFIT (SLIGHT W)** [Green: 0x2ECC71]
   * 0.91 to 1.09 \rightarrow 🤝 **FAIR TRADE** [Blue: 0x3498DB]
   * 0.60 to 0.90 \rightarrow ⚠️ **LOSS (SLIGHT L)** [Orange: 0xE67E22]
   * < 0.60 \rightarrow 🛑 **SEVERE DEFICIT (MASSIVE L)** [Red: 0xE74C3C]
## ⚙️ Administrative & Data Population Scripts
Maintained inside the root environment directory for cluster upkeep operations:
 * cloud_items_fetch.py: A **zero-dependency utility script** running on pure Python standard libraries (urllib). Bypasses panel RAM-cap limits to safely scan, catalog, and export an unrestricted inventory ledger (cloudinary_images.json) of your secure Cloudinary image links.
 * bulk_update_links.py: Loads clean mappings out of verified lists, stacks them inside a performance-optimized pymongo.UpdateOne staging array, and dispatches a consolidated bulk_write transaction payload directly to your production cluster collection to register image_link targets instantly.
 * bulk_upload_webp.py: Intercepts local computer image folders, runs alphanumeric character sanitization on resource keys to conform with Discord API parameters, and sequences base64 data streams straight into your Developer Portal app emoji slots. Contains a self-healing wait loop that monitors 429 Retry-After indicators to automatically pause and resume across Discord rate limits without crashing the terminal thread.

## 🔮 Future Roadmap (Context for Expansion)
No future plans.
