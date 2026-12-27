import asyncio
import logging
import random
import time
from datetime import datetime, timezone

import discord
from discord.ext import commands
from pymongo.errors import PyMongoError

from cogs.level_system._utils import database, image_gen
from cogs.level_system._utils.math import level_from_xp, xp_for_level

logger = logging.getLogger(__name__)

_MAX_COOLDOWN_ENTRIES = 10_000
_PRUNE_INTERVAL = 500
_MIN_COOLDOWN_MAX_AGE = 3600.0
_MAX_VC_SESSION_AGE_SECONDS = 86_400.0


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_active_voice_state(voice_state: discord.VoiceState | None) -> bool:
    if voice_state is None:
        return False
    return not (
        voice_state.self_mute
        or voice_state.self_deaf
        or voice_state.mute
        or voice_state.deaf
    )


def _has_channel_perms(
    channel,
    me: discord.Member,
    *,
    require_attach_files: bool = False,
) -> bool:
    if channel is None or not hasattr(channel, "permissions_for") or not hasattr(channel, "send"):
        return False
    if isinstance(channel, discord.Thread) and (
        getattr(channel, "archived", False) or getattr(channel, "locked", False)
    ):
        return False
    perms = channel.permissions_for(me)
    if not perms.view_channel:
        return False
    if isinstance(channel, discord.Thread):
        if not perms.send_messages_in_threads:
            return False
    else:
        if not perms.send_messages:
            return False
    if require_attach_files and not perms.attach_files:
        return False
    return True


class LevelSystemCore(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._vc_scan_task: asyncio.Task | None = None
        self._text_cooldowns: dict[tuple[int, int], float] = {}
        self._reaction_cooldowns: dict[tuple[int, int], float] = {}
        self._in_flight_text: set[tuple[int, int]] = set()
        self._in_flight_reaction: set[tuple[int, int]] = set()
        self._cooldown_writes = 0

    def clear_user_cooldowns(self, guild_id: int, user_id: int) -> None:
        key = (guild_id, user_id)
        self._text_cooldowns.pop(key, None)
        self._reaction_cooldowns.pop(key, None)

    def _is_on_cooldown(
        self,
        cache: dict[tuple[int, int], float],
        key: tuple[int, int],
        cooldown_seconds: float,
        mono_now: float,
    ) -> bool:
        if cooldown_seconds <= 0:
            return False
        last_ts = cache.get(key)
        if last_ts is None:
            return False
        if mono_now - last_ts < cooldown_seconds:
            return True
        cache.pop(key, None)
        return False

    def _record_cooldown(
        self,
        cache: dict[tuple[int, int], float],
        key: tuple[int, int],
        cooldown_seconds: float,
        mono_now: float,
    ) -> None:
        if cooldown_seconds <= 0:
            cache.pop(key, None)
            return
        if key in cache:
            del cache[key]
        cache[key] = mono_now
        self._cooldown_writes += 1
        if len(cache) > _MAX_COOLDOWN_ENTRIES or self._cooldown_writes >= _PRUNE_INTERVAL:
            self._cooldown_writes = 0
            self._prune_cooldown_cache(
                cache,
                max(float(cooldown_seconds), _MIN_COOLDOWN_MAX_AGE),
                mono_now,
            )

    def _prune_cooldown_cache(
        self,
        cache: dict[tuple[int, int], float],
        max_age: float,
        mono_now: float,
    ) -> None:
        cutoff = mono_now - max_age
        stale_keys = [k for k, ts in cache.items() if ts <= cutoff]
        for k in stale_keys:
            cache.pop(k, None)
        while len(cache) > _MAX_COOLDOWN_ENTRIES:
            cache.pop(next(iter(cache)), None)

    async def cog_load(self):
        self._vc_scan_task = asyncio.create_task(self._startup_vc_scan())

    async def cog_unload(self):
        if self._vc_scan_task and not self._vc_scan_task.done():
            self._vc_scan_task.cancel()
            try:
                await self._vc_scan_task
            except asyncio.CancelledError:
                pass
        self._vc_scan_task = None

    async def _startup_vc_scan(self):
        try:
            await self.bot.wait_until_ready()
            now = datetime.now(timezone.utc)
            for guild in list(self.bot.guilds):
                config = await database.get_guild_config(self.bot, guild.id)
                active_eligible_ids: set[int] = set()
                for channel in (*guild.voice_channels, *guild.stage_channels):
                    for member in list(channel.members):
                        if member.bot:
                            continue
                        if self._is_vc_eligible(member, channel, member.voice, config):
                            active_eligible_ids.add(member.id)
                            user_data = await database.get_user_data(self.bot, guild.id, member.id)
                            existing_join = user_data.get("last_vc_join")
                            if existing_join is not None and user_data.get("in_server", True):
                                age = (now - _to_utc(existing_join)).total_seconds()
                                if 0.0 <= age <= _MAX_VC_SESSION_AGE_SECONDS:
                                    continue
                            await database.save_user_data(
                                self.bot,
                                guild.id,
                                member.id,
                                {"last_vc_join": now, "in_server": True},
                            )
                        else:
                            user_data = await database.get_user_data(self.bot, guild.id, member.id)
                            if user_data.get("last_vc_join") is not None:
                                # Clear rather than settle because exact mute/alone time during downtime is unknown.
                                await database.save_user_data(
                                    self.bot,
                                    guild.id,
                                    member.id,
                                    {"last_vc_join": None},
                                )

                # Anti-exploit: clear stale last_vc_join for members who left VC while the bot was offline.
                # We clear rather than settle because the exact disconnect time during downtime is unknown.
                if database.is_db_available(self.bot) and await database.ensure_indexes(self.bot):
                    client = getattr(self.bot, "mongo_client", None)
                    if client is not None:
                        clear_filter: dict = {"guild_id": guild.id, "last_vc_join": {"$ne": None}}
                        if active_eligible_ids:
                            clear_filter["user_id"] = {"$nin": list(active_eligible_ids)}
                        try:
                            await asyncio.wait_for(
                                client[database.DB_NAME][database.USERS_COLLECTION].update_many(
                                    clear_filter,
                                    {"$set": {"last_vc_join": None}},
                                ),
                                timeout=database.DB_TIMEOUT,
                            )
                        except (PyMongoError, asyncio.TimeoutError) as exc:
                            logger.warning(
                                "Failed to clear stale VC joins during startup for guild=%s: %s",
                                guild.id,
                                exc,
                            )
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("Startup VC scan failed")

    def calculate_level_from_xp(self, xp: int) -> int:
        return level_from_xp(xp)

    def _is_vc_eligible(
        self,
        member: discord.Member,
        channel,
        voice_state: discord.VoiceState | None,
        config: dict,
    ) -> bool:
        if member.bot or channel is None or voice_state is None:
            return False
        if not config.get("vc_xp_enabled", True) or config.get("vc_xp_per_minute", 5) <= 0:
            return False
        if member.guild.afk_channel and channel.id == member.guild.afk_channel.id:
            return False
        if not _is_active_voice_state(voice_state):
            return False
        active_other_peers = sum(
            1
            for peer in channel.members
            if not peer.bot
            and peer.id != member.id
            and _is_active_voice_state(getattr(peer, "voice", None))
        )
        return active_other_peers >= 1

    async def _settle_vc_xp(self, member: discord.Member, config: dict, now: datetime):
        user_data = await database.get_user_data(self.bot, member.guild.id, member.id)
        join_time = user_data.get("last_vc_join")
        if not join_time:
            return

        if member.guild.get_member(member.id) is None or not user_data.get("in_server", True):
            await database.save_user_data(
                self.bot,
                member.guild.id,
                member.id,
                {"last_vc_join": None, "in_server": False},
            )
            return

        delta_minutes = max(0.0, (now - _to_utc(join_time)).total_seconds() / 60.0)
        xp_per_min = config.get("vc_xp_per_minute", 5)
        gained = int(delta_minutes * xp_per_min)

        if config.get("vc_xp_enabled", True) and xp_per_min > 0 and gained > 0:
            updated = await database.grant_xp_atomic(
                self.bot,
                member.guild.id,
                member.id,
                gained,
                vc_xp_gain=gained,
                extra_set={"last_vc_join": None},
            )
            if updated:
                await self.handle_level_up(member.guild, member, updated, config)
        else:
            await database.save_user_data(
                self.bot,
                member.guild.id,
                member.id,
                {"last_vc_join": None},
            )

    def _resolve_level_up_channel(
        self,
        guild: discord.Guild,
        config: dict,
        fallback_channel=None,
    ):
        configured_candidates = []
        thread_id = config.get("level_up_thread_id")
        if thread_id:
            configured_candidates.append(guild.get_thread(thread_id))

        channel_id = config.get("level_up_channel")
        if channel_id:
            configured_candidates.append(guild.get_channel(channel_id))

        fallback_candidates = []
        if fallback_channel is not None:
            fallback_candidates.append(fallback_channel)

        system_channel = getattr(guild, "system_channel", None)
        if system_channel is not None:
            fallback_candidates.append(system_channel)

        def _dedupe(items):
            seen: set = set()
            unique = []
            for ch in items:
                if ch is None:
                    continue
                key = getattr(ch, "id", None)
                marker = ("id", key) if key is not None else ("obj", id(ch))
                if marker in seen:
                    continue
                seen.add(marker)
                unique.append(ch)
            return unique

        me = getattr(guild, "me", None)
        if me is None:
            for ch in _dedupe((*configured_candidates, *fallback_candidates)):
                if not hasattr(ch, "send"):
                    continue
                if isinstance(ch, discord.Thread) and (
                    getattr(ch, "archived", False) or getattr(ch, "locked", False)
                ):
                    continue
                return ch
            return None

        # Honor an explicitly configured thread/channel even if attach_files is False
        # (handle_level_up sends text-only rather than jumping to an unrelated channel).
        for ch in _dedupe(configured_candidates):
            if _has_channel_perms(ch, me, require_attach_files=False):
                return ch

        fallbacks = _dedupe((*fallback_candidates, *getattr(guild, "text_channels", ())))
        for ch in fallbacks:
            if _has_channel_perms(ch, me, require_attach_files=True):
                return ch
        for ch in fallbacks:
            if _has_channel_perms(ch, me, require_attach_files=False):
                return ch
        return None

    async def handle_level_up(
        self,
        guild: discord.Guild,
        member: discord.Member,
        user_data: dict,
        config: dict,
        fallback_channel=None,
    ):
        current_xp = user_data.get("xp") or 0
        new_level = level_from_xp(current_xp)
        if new_level <= (user_data.get("level") or 0):
            return

        claimed = await database.claim_level_up(self.bot, guild.id, member.id, new_level)
        if claimed is None:
            return

        raw_claimed_xp = claimed.get("xp")
        current_xp = current_xp if raw_claimed_xp is None else raw_claimed_xp
        content = f"{member.mention} just hit Level {new_level}. Good work staying active in the server."
        target_channel = self._resolve_level_up_channel(guild, config, fallback_channel)

        if target_channel is not None:
            me = getattr(guild, "me", None)
            can_attach = (
                me is None
                or not hasattr(target_channel, "permissions_for")
                or bool(target_channel.permissions_for(me).attach_files)
            )
            image_bytes = None
            if can_attach:
                try:
                    rank_pos = await database.get_user_rank(
                        self.bot,
                        guild.id,
                        member.id,
                        sort_by_vc=False,
                        score=current_xp,
                    )
                    if rank_pos is not None:
                        next_level_xp = xp_for_level(new_level + 1)
                        avatar_asset = member.display_avatar.replace(size=512, static_format="png")
                        avatar_url = str(avatar_asset)
                        header_text = "LEVELED UP!"

                        image_bytes = image_gen.get_cached_card(
                            user_id=member.id,
                            xp=current_xp,
                            level=new_level,
                            rank=rank_pos,
                            display_name=member.display_name,
                            avatar_url=avatar_url,
                            header_text=header_text,
                        )
                        if image_bytes is None:
                            try:
                                avatar_bytes = await asyncio.wait_for(
                                    avatar_asset.read(),
                                    timeout=5.0,
                                )
                                cache_avatar_url: str | None = avatar_url if avatar_bytes else None
                            except (discord.HTTPException, asyncio.TimeoutError):
                                avatar_bytes = b""
                                cache_avatar_url = None
                            image_bytes = await asyncio.to_thread(
                                image_gen.generate_rank_card,
                                member.display_name,
                                avatar_bytes,
                                new_level,
                                current_xp,
                                next_level_xp,
                                rank_pos,
                                header_text=header_text,
                                user_id=member.id,
                                avatar_url=cache_avatar_url,
                            )
                except Exception:
                    logger.exception(
                        "Failed to generate rank card for level up in guild=%s user=%s",
                        guild.id,
                        member.id,
                    )
                    if image_bytes is not None:
                        image_bytes.close()
                        image_bytes = None

            try:
                if image_bytes is not None:
                    await target_channel.send(
                        content=content,
                        file=discord.File(fp=image_bytes, filename="levelup.webp"),
                    )
                else:
                    await target_channel.send(content=content)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning(
                    "Failed to send level-up message in guild=%s channel=%s: %s",
                    guild.id,
                    getattr(target_channel, "id", None),
                    exc,
                )
            finally:
                if image_bytes is not None:
                    image_bytes.close()

        role_rewards = config.get("role_rewards") or {}
        parsed_rewards: list[tuple[int, int]] = []
        for level_str, role_id in role_rewards.items():
            try:
                parsed_rewards.append((int(level_str), int(role_id)))
            except (TypeError, ValueError):
                logger.warning(
                    "Invalid role reward entry in guild=%s: %r -> %r",
                    guild.id,
                    level_str,
                    role_id,
                )

        highest_earned_role_id = None
        for level_req, role_id in sorted(parsed_rewards, key=lambda item: item[0]):
            if new_level >= level_req:
                highest_earned_role_id = role_id

        if highest_earned_role_id is not None:
            bot_member = guild.me
            if bot_member is None or not bot_member.guild_permissions.manage_roles:
                return

            roles_to_add = []
            roles_to_remove = []
            seen_add = set()
            seen_remove = set()
            for _, role_id in parsed_rewards:
                role = guild.get_role(role_id)
                if not role:
                    continue
                if role.is_default() or role.managed or role >= bot_member.top_role:
                    continue
                if role_id == highest_earned_role_id:
                    if role not in member.roles and role.id not in seen_add:
                        roles_to_add.append(role)
                        seen_add.add(role.id)
                elif role in member.roles and role.id not in seen_remove:
                    roles_to_remove.append(role)
                    seen_remove.add(role.id)

            try:
                if roles_to_remove:
                    await member.remove_roles(*roles_to_remove, reason=f"Level up to {new_level}")
                if roles_to_add:
                    await member.add_roles(*roles_to_add, reason=f"Level up to {new_level}")
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.warning(
                    "Failed to manage role rewards in guild=%s user=%s: %s",
                    guild.id,
                    member.id,
                    exc,
                )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return

        config = await database.get_guild_config(self.bot, message.guild.id)

        if message.channel.id in config.get("spam_channels_blacklist", []):
            return
        if len(message.content.strip()) < config.get("spam_min_length", 5):
            return

        key = (message.guild.id, message.author.id)
        cooldown = config.get("text_cooldown", 60)
        mono_now = time.monotonic()
        if self._is_on_cooldown(self._text_cooldowns, key, cooldown, mono_now):
            return

        track_in_flight = cooldown > 0
        if track_in_flight:
            if key in self._in_flight_text:
                return
            self._in_flight_text.add(key)

        updated = None
        try:
            min_xp = config.get("text_min_xp", 15)
            max_xp = config.get("text_max_xp", 25)
            xp_gain = random.randint(min_xp, max(min_xp, max_xp))
            now = datetime.now(timezone.utc)

            updated = await database.grant_xp_atomic(
                self.bot,
                message.guild.id,
                message.author.id,
                xp_gain,
                cooldown_field="last_text_xp",
                cooldown_seconds=cooldown,
                now=now,
            )
            if updated is not None:
                self._record_cooldown(self._text_cooldowns, key, cooldown, mono_now)
        finally:
            if track_in_flight:
                self._in_flight_text.discard(key)

        if updated is not None:
            await self.handle_level_up(
                message.guild,
                message.author,
                updated,
                config,
                fallback_channel=message.channel,
            )

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if not payload.guild_id:
            return

        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return

        member = payload.member or guild.get_member(payload.user_id)
        if member is None or member.bot:
            return

        config = await database.get_guild_config(self.bot, payload.guild_id)
        if payload.channel_id in config.get("spam_channels_blacklist", []):
            return

        key = (payload.guild_id, payload.user_id)
        cooldown = config.get("reaction_cooldown", 60)
        mono_now = time.monotonic()
        if self._is_on_cooldown(self._reaction_cooldowns, key, cooldown, mono_now):
            return

        track_in_flight = cooldown > 0
        if track_in_flight:
            if key in self._in_flight_reaction:
                return
            self._in_flight_reaction.add(key)

        updated = None
        channel = None
        try:
            now = datetime.now(timezone.utc)
            user_data = await database.get_user_data(self.bot, payload.guild_id, payload.user_id)
            last_rxn_time = user_data.get("last_reaction_xp")
            if last_rxn_time and cooldown > 0:
                if (now - _to_utc(last_rxn_time)).total_seconds() < cooldown:
                    return

            channel = self.bot.get_channel(payload.channel_id)
            if channel is None:
                return

            message = discord.utils.get(self.bot.cached_messages, id=payload.message_id)
            if message is None:
                try:
                    message = await channel.fetch_message(payload.message_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    return

            if message.author.bot or message.author.id == payload.user_id:
                return

            xp_gain = random.randint(5, 10)
            updated = await database.grant_xp_atomic(
                self.bot,
                payload.guild_id,
                payload.user_id,
                xp_gain,
                cooldown_field="last_reaction_xp",
                cooldown_seconds=cooldown,
                now=now,
            )
            if updated is not None:
                self._record_cooldown(self._reaction_cooldowns, key, cooldown, mono_now)
        finally:
            if track_in_flight:
                self._in_flight_reaction.discard(key)

        if updated is not None:
            await self.handle_level_up(
                guild,
                member,
                updated,
                config,
                fallback_channel=channel,
            )

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if member.bot:
            return

        config = await database.get_guild_config(self.bot, member.guild.id)
        now = datetime.now(timezone.utc)
        member_present = member.guild.get_member(member.id) is not None

        if not member_present:
            await self._settle_vc_xp(member, config, now)
            if before.channel is not None and before.channel != after.channel:
                active_remaining = [
                    m
                    for m in before.channel.members
                    if not m.bot
                    and m.id != member.id
                    and _is_active_voice_state(getattr(m, "voice", None))
                ]
                if len(active_remaining) == 1:
                    await self._settle_vc_xp(active_remaining[0], config, now)
            return

        is_eligible = self._is_vc_eligible(member, after.channel, after, config)
        if after.channel is None or not is_eligible:
            await self._settle_vc_xp(member, config, now)
        else:
            user_data = await database.get_user_data(self.bot, member.guild.id, member.id)
            if user_data.get("last_vc_join") is None:
                await database.save_user_data(
                    self.bot,
                    member.guild.id,
                    member.id,
                    {"last_vc_join": now, "in_server": True},
                )

        if before.channel != after.channel and before.channel is not None:
            active_remaining = [
                m
                for m in before.channel.members
                if not m.bot
                and m.id != member.id
                and _is_active_voice_state(getattr(m, "voice", None))
            ]
            if len(active_remaining) == 1:
                await self._settle_vc_xp(active_remaining[0], config, now)

        if after.channel is not None:
            channel_allows_xp = (
                config.get("vc_xp_enabled", True)
                and config.get("vc_xp_per_minute", 5) > 0
                and not (
                    member.guild.afk_channel
                    and after.channel.id == member.guild.afk_channel.id
                )
            )
            active_after_peers = [
                m
                for m in after.channel.members
                if not m.bot
                and m.id != member.id
                and _is_active_voice_state(getattr(m, "voice", None))
            ]
            active_after_count = len(active_after_peers) + (
                1 if _is_active_voice_state(after) else 0
            )
            if channel_allows_xp and active_after_count >= 2:
                for peer in active_after_peers:
                    peer_data = await database.get_user_data(
                        self.bot,
                        member.guild.id,
                        peer.id,
                    )
                    if peer_data.get("last_vc_join") is None:
                        await database.save_user_data(
                            self.bot,
                            member.guild.id,
                            peer.id,
                            {"last_vc_join": now, "in_server": True},
                        )
            elif before.channel == after.channel and len(active_after_peers) == 1:
                # Peer muted/deafened (or VC XP was disabled) leaving < 2 active humans.
                await self._settle_vc_xp(active_after_peers[0], config, now)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot:
            return
        await database.set_member_in_server(self.bot, member.guild.id, member.id, False)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        await database.set_member_in_server(self.bot, member.guild.id, member.id, True)


async def setup(bot):
    await bot.add_cog(LevelSystemCore(bot))
