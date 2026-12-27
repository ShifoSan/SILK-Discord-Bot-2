import asyncio
import logging

import discord
from discord import app_commands, ui
from discord.ext import commands

from cogs.level_system._bot_config.base import (
    COLOR_ERROR,
    COLOR_INFO,
    build_card_container,
    guild_icon_url,
)
from cogs.level_system._bot_config.main_menu import ConfigPasswordModal
from cogs.level_system._utils import database, image_gen
from cogs.level_system._utils.math import level_from_xp, xp_for_level

logger = logging.getLogger(__name__)


def _format_permissions(permissions: list[str]) -> str:
    return ", ".join(perm.replace("_", " ").title() for perm in permissions)


def _db_unavailable_embed() -> discord.Embed:
    return discord.Embed(
        description="⚠️ Database is currently unavailable. Please try again later.",
        color=discord.Color.red(),
    )


async def _send_guild_only_error(interaction: discord.Interaction) -> None:
    embed = discord.Embed(
        description="⛔ This command can only be used inside a server.",
        color=discord.Color.red(),
    )
    try:
        await interaction.response.send_message(embed=embed, ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        pass


def _db_unavailable_view() -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(
        build_card_container(
            title="Database Unavailable",
            body="⚠️ Database is currently unavailable. Please try again later.",
            footer="S.I.L.K. Level System",
            accent_color=COLOR_ERROR,
        )
    )
    return view


def _build_stats_view(guild: discord.Guild, config: dict) -> ui.LayoutView:
    text_min = config.get("text_min_xp", 0)
    text_max = config.get("text_max_xp", 0)
    text_cd = config.get("text_cooldown", 0)
    react_cd = config.get("reaction_cooldown", 0)
    vc_enabled = "Enabled" if config.get("vc_xp_enabled", False) else "Disabled"
    vc_rate = config.get("vc_xp_per_minute", 0)
    spam_min = config.get("spam_min_length", 0)
    blacklist_count = len(config.get("spam_channels_blacklist") or [])
    reward_count = len(config.get("role_rewards") or {})
    lvl_up_chan = config.get("level_up_channel")
    lvl_up_thread = config.get("level_up_thread_id")

    lines = [
        f"**Text XP:** {text_min}–{text_max} XP ({text_cd}s cooldown)",
        f"**Reaction Cooldown:** {react_cd}s",
        f"**VC XP:** {vc_enabled} ({vc_rate} XP/min)",
        f"**Spam Filter:** Min length {spam_min} • {blacklist_count} blacklisted channel(s)",
        f"**Role Rewards:** {reward_count}",
        f"**Level-Up Channel:** {f'<#{lvl_up_chan}>' if lvl_up_chan else 'Not Set'}",
        f"**Level-Up Thread:** {f'<#{lvl_up_thread}>' if lvl_up_thread else 'None'}",
    ]
    view = ui.LayoutView(timeout=None)
    view.add_item(
        build_card_container(
            title="Level System Configuration",
            body="\n".join(lines),
            footer=f"{guild.name} • Use /bot_config to edit settings",
            accent_color=COLOR_INFO,
            thumbnail_url=guild_icon_url(guild),
        )
    )
    return view


class _LevelBaseCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        err: BaseException = (
            error.original if isinstance(error, app_commands.CommandInvokeError) else error
        )
        cmd_name = interaction.command.qualified_name if interaction.command else "unknown"

        if isinstance(err, app_commands.MissingPermissions):
            perms = _format_permissions(err.missing_permissions)
            description = f"⛔ You are missing the required permission(s): **{perms}**."
        elif isinstance(err, app_commands.BotMissingPermissions):
            perms = _format_permissions(err.missing_permissions)
            description = f"⛔ I am missing the required permission(s): **{perms}**."
        elif isinstance(err, app_commands.CommandOnCooldown):
            description = (
                f"⏳ This command is on cooldown. Try again in **{err.retry_after:.1f}s**."
            )
        else:
            logger.exception(
                "Unhandled error in level command '%s'",
                cmd_name,
                exc_info=(type(err), err, err.__traceback__),
            )
            description = "⚠️ Something went wrong while running this command. Please try again later."

        embed = discord.Embed(description=description, color=discord.Color.red())

        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            logger.debug("Failed to deliver error embed for command '%s'", cmd_name)


class LeaderboardPaginationView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, sort_by_vc: bool) -> None:
        super().__init__(timeout=120)
        self.bot = bot
        self.guild_id = guild_id
        self.sort_by_vc = sort_by_vc
        self.current_page = 0
        self.limit = 10
        self.has_next = False
        self.message: discord.Message | None = None
        self._lock = asyncio.Lock()

    async def generate_embed(self, guild: discord.Guild) -> discord.Embed:
        users = await database.get_top_users(
            self.bot,
            self.guild_id,
            self.limit + 1,
            self.current_page * self.limit,
            self.sort_by_vc,
        )

        if users is None:
            self.has_next = False
            self.prev_button.disabled = self.current_page == 0
            self.next_button.disabled = True
            return _db_unavailable_embed()

        self.has_next = len(users) > self.limit
        page_users = users[: self.limit]
        self.prev_button.disabled = self.current_page == 0
        self.next_button.disabled = not self.has_next

        embed = discord.Embed(
            title=f"{guild.name} Leaderboard",
            description=f"Sorting by **{'Voice XP' if self.sort_by_vc else 'Total XP'}**",
            color=discord.Color.blue(),
        )
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.set_footer(text=f"Page {self.current_page + 1}")

        if not page_users:
            embed.add_field(name="No Data", value="Nobody is on the leaderboard yet!")
            return embed

        lines = []
        for i, u in enumerate(page_users):
            rank = (self.current_page * self.limit) + i + 1
            member = guild.get_member(u["user_id"])
            name = member.display_name if member else f"Unknown User ({u['user_id']})"
            xp = (u.get("vc_xp") if self.sort_by_vc else u.get("xp")) or 0
            level = level_from_xp(u.get("xp") or 0)
            lines.append(f"**#{rank}** | {name} - Lvl {level} | {xp:,} XP")

        embed.description += "\n\n" + "\n".join(lines)
        return embed

    async def _change_page(self, interaction: discord.Interaction, delta: int) -> None:
        await interaction.response.defer()
        if interaction.guild is None or self.is_finished():
            return
        if self._lock.locked():
            return
        async with self._lock:
            if self.is_finished():
                return
            if delta < 0 and self.current_page <= 0:
                return
            if delta > 0 and not self.has_next:
                return
            prev_page = self.current_page
            self.current_page += delta
            embed = await self.generate_embed(interaction.guild)
            if self.is_finished():
                return
            target_msg = interaction.message or self.message
            if target_msg is not None:
                try:
                    await target_msg.edit(embed=embed, view=self)
                except (discord.NotFound, discord.HTTPException):
                    self.current_page = prev_page

    @discord.ui.button(emoji="⬅️", style=discord.ButtonStyle.secondary)
    async def prev_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self._change_page(interaction, -1)

    @discord.ui.button(emoji="➡️", style=discord.ButtonStyle.secondary)
    async def next_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self._change_page(interaction, 1)

    async def on_timeout(self) -> None:
        changed = False
        for btn in (self.prev_button, self.next_button):
            if not btn.disabled:
                btn.disabled = True
                changed = True
        if changed and self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass


class LevelSystemCommands(_LevelBaseCog):
    @app_commands.command(name="rank", description="Displays your rank or another user's rank.")
    @app_commands.guild_only()
    async def rank(self, interaction: discord.Interaction, user: discord.Member | None = None) -> None:
        if interaction.guild is None:
            await _send_guild_only_error(interaction)
            return
        await interaction.response.defer(thinking=True)

        target = user or interaction.user
        if target.bot:
            await interaction.followup.send("Bots do not have ranks.")
            return

        if not database.is_db_available(self.bot):
            try:
                await interaction.followup.send(embed=_db_unavailable_embed())
            except (discord.NotFound, discord.HTTPException):
                pass
            return

        user_data = await database.get_user_data(self.bot, interaction.guild_id, target.id)
        current_xp = user_data.get("xp") or 0
        rank_pos = await database.get_user_rank(
            self.bot,
            interaction.guild_id,
            target.id,
            sort_by_vc=False,
            score=current_xp,
        )
        if rank_pos is None:
            try:
                await interaction.followup.send(embed=_db_unavailable_embed())
            except (discord.NotFound, discord.HTTPException):
                pass
            return

        level = level_from_xp(current_xp)
        next_level_xp = xp_for_level(level + 1)
        avatar_asset = target.display_avatar.replace(size=512, static_format="png")
        avatar_url = str(avatar_asset)
        header_text = "PLAYER STATUS"

        image_bytes = image_gen.get_cached_card(
            user_id=target.id,
            xp=current_xp,
            level=level,
            rank=rank_pos,
            display_name=target.display_name,
            avatar_url=avatar_url,
            header_text=header_text,
        )
        if image_bytes is None:
            try:
                avatar_bytes = await asyncio.wait_for(avatar_asset.read(), timeout=5.0)
                cache_avatar_url: str | None = avatar_url if avatar_bytes else None
            except (discord.HTTPException, asyncio.TimeoutError):
                avatar_bytes = b""
                cache_avatar_url = None

            image_bytes = await asyncio.to_thread(
                image_gen.generate_rank_card,
                target.display_name,
                avatar_bytes,
                level,
                current_xp,
                next_level_xp,
                rank_pos,
                header_text=header_text,
                user_id=target.id,
                avatar_url=cache_avatar_url,
            )

        try:
            file = discord.File(fp=image_bytes, filename="rank.webp")
            await interaction.followup.send(file=file)
        except (discord.NotFound, discord.HTTPException) as exc:
            logger.warning(
                "Failed to send rank card in guild=%s user=%s: %s",
                interaction.guild_id,
                target.id,
                exc,
            )
        finally:
            if image_bytes is not None:
                image_bytes.close()

    @app_commands.command(name="leaderboard", description="Displays the server leaderboard.")
    @app_commands.guild_only()
    async def leaderboard(
        self,
        interaction: discord.Interaction,
        page: app_commands.Range[int, 1, 1000] = 1,
        voice_lb: bool = False,
    ) -> None:
        if interaction.guild is None:
            await _send_guild_only_error(interaction)
            return
        await interaction.response.defer(thinking=True)

        view = LeaderboardPaginationView(self.bot, interaction.guild_id, voice_lb)
        view.current_page = page - 1

        embed = await view.generate_embed(interaction.guild)
        try:
            msg = await interaction.followup.send(embed=embed, view=view, wait=True)
            view.message = msg
        except (discord.NotFound, discord.HTTPException) as exc:
            logger.warning(
                "Failed to send leaderboard in guild=%s: %s",
                interaction.guild_id,
                exc,
            )


class BotConfigCommand(_LevelBaseCog):
    @app_commands.command(name="bot_config", description="Configure S.I.L.K. modules.")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def run_bot_config(
        self,
        interaction: discord.Interaction,
        show_stats: bool = False,
    ) -> None:
        if interaction.guild is None:
            await _send_guild_only_error(interaction)
            return
        if show_stats:
            await interaction.response.defer(ephemeral=True, thinking=True)
            if not database.is_db_available(self.bot):
                try:
                    await interaction.followup.send(view=_db_unavailable_view(), ephemeral=True)
                except discord.NotFound:
                    pass
                return

            config = await database.get_guild_config(self.bot, interaction.guild_id)
            view = _build_stats_view(interaction.guild, config)
            try:
                await interaction.followup.send(view=view, ephemeral=True)
            except discord.NotFound:
                pass
        else:
            await interaction.response.send_modal(ConfigPasswordModal(self.bot, interaction.user.id))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LevelSystemCommands(bot))
    await bot.add_cog(BotConfigCommand(bot))
