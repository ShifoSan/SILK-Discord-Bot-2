import asyncio
import logging
import random
from datetime import datetime, timezone

import discord
from discord.ext import commands

from cogs.level_system._utils import database, image_gen
from cogs.level_system._utils.math import level_from_xp, xp_for_level

logger = logging.getLogger(__name__)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class LevelSystemCore(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._vc_scan_task: asyncio.Task | None = None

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
                for channel in (*guild.voice_channels, *guild.stage_channels):
                    for member in list(channel.members):
                        if member.bot:
                            continue
                        if self._is_vc_eligible(member, channel, member.voice, config):
                            await database.save_user_data(
                                self.bot,
                                guild.id,
                                member.id,
                                {"last_vc_join": now, "in_server": True},
                            )
                        else:
                            user_data = await database.get_user_data(self.bot, guild.id, member.id)
                            if user_data.get("last_vc_join") is not None:
                                await database.save_user_data(
                                    self.bot,
                                    guild.id,
                                    member.id,
                                    {"last_vc_join": None},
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
        if voice_state.self_mute or voice_state.self_deaf or voice_state.mute or voice_state.deaf:
            return False
        return sum(1 for m in channel.members if not m.bot) >= 2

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
        thread_id = config.get("level_up_thread_id")
        if thread_id:
            thread = guild.get_thread(thread_id)
            if (
                thread is not None
                and not getattr(thread, "archived", False)
                and not getattr(thread, "locked", False)
            ):
                return thread

        channel_id = config.get("level_up_channel")
        if channel_id:
            channel = guild.get_channel(channel_id)
            if channel is not None:
                return channel

        if fallback_channel is not None:
            return fallback_channel

        system_channel = getattr(guild, "system_channel", None)
        if system_channel is not None:
            return system_channel

        me = getattr(guild, "me", None)
        if me is not None:
            for channel in guild.text_channels:
                if channel.permissions_for(me).send_messages:
                    return channel

        return None

    async def handle_level_up(
        self,
        guild: discord.Guild,
        member: discord.Member,
        user_data: dict,
        config: dict,
        fallback_channel=None,
    ):
        current_xp = user_data.get("xp", 0)
        new_level = level_from_xp(current_xp)
        if new_level <= user_data.get("level", 0):
            return

        claimed = await database.claim_level_up(self.bot, guild.id, member.id, new_level)
        if claimed is None:
            return

        current_xp = claimed.get("xp", current_xp)
        content = f"{member.mention} just hit Level {new_level}. Good work staying active in the server."
        target_channel = self._resolve_level_up_channel(guild, config, fallback_channel)

        if target_channel is not None:
            image_bytes = None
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
                    avatar_bytes = await asyncio.wait_for(avatar_asset.read(), timeout=5.0)
                    image_bytes = await asyncio.to_thread(
                        image_gen.generate_rank_card,
                        member.display_name,
                        avatar_bytes,
                        new_level,
                        current_xp,
                        next_level_xp,
                        rank_pos,
                    )
            except Exception:
                logger.exception(
                    "Failed to generate rank card for level up in guild=%s user=%s",
                    guild.id,
                    member.id,
                )
                image_bytes = None

            try:
                if image_bytes:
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
        if len(message.content) < config.get("spam_min_length", 5):
            return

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
            cooldown_seconds=config.get("text_cooldown", 60),
            now=now,
        )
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

        now = datetime.now(timezone.utc)
        cooldown = config.get("reaction_cooldown", 60)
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

        if member.guild.get_member(member.id) is None:
            await self._settle_vc_xp(member, config, now)
            if before.channel is not None and before.channel != after.channel:
                remaining = [m for m in before.channel.members if not m.bot and m.id != member.id]
                if len(remaining) == 1:
                    await self._settle_vc_xp(remaining[0], config, now)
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

        if before.channel != after.channel:
            if before.channel is not None:
                remaining = [m for m in before.channel.members if not m.bot and m.id != member.id]
                if len(remaining) == 1:
                    await self._settle_vc_xp(remaining[0], config, now)

            if (
                after.channel is not None
                and config.get("vc_xp_enabled", True)
                and config.get("vc_xp_per_minute", 5) > 0
            ):
                non_bot_after = [m for m in after.channel.members if not m.bot]
                if len(non_bot_after) >= 2:
                    for peer in non_bot_after:
                        if peer.id == member.id:
                            continue
                        if self._is_vc_eligible(peer, after.channel, peer.voice, config):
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
