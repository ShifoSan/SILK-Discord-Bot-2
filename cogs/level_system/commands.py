import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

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

    async def generate_embed(self, guild: discord.Guild) -> discord.Embed:
        users = await database.get_top_users(
            self.bot,
            self.guild_id,
            self.limit,
            self.current_page * self.limit,
            self.sort_by_vc,
        )

        embed = discord.Embed(
            title=f"{guild.name} Leaderboard",
            description=f"Sorting by **{'Voice XP' if self.sort_by_vc else 'Total XP'}**",
            color=discord.Color.blue(),
        )
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)

        if users is None:
            return _db_unavailable_embed()

        if not users:
            embed.add_field(name="No Data", value="Nobody is on the leaderboard yet!")
            return embed

        lines = []
        for i, u in enumerate(users):
            rank = (self.current_page * self.limit) + i + 1
            member = guild.get_member(u["user_id"])
            name = member.display_name if member else f"Unknown User ({u['user_id']})"
            xp = u.get("vc_xp", 0) if self.sort_by_vc else u.get("xp", 0)
            level = level_from_xp(u.get("xp", 0))
            lines.append(f"**#{rank}** | {name} - Lvl {level} | {xp} XP")

        embed.description += "\n\n" + "\n".join(lines)
        embed.set_footer(text=f"Page {self.current_page + 1}")
        return embed

    @discord.ui.button(emoji="⬅️", style=discord.ButtonStyle.secondary)
    async def prev_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.defer()
        if self.current_page > 0:
            self.current_page -= 1
            embed = await self.generate_embed(interaction.guild)
            try:
                await interaction.message.edit(embed=embed, view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

    @discord.ui.button(emoji="➡️", style=discord.ButtonStyle.secondary)
    async def next_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.defer()
        users = await database.get_top_users(
            self.bot,
            self.guild_id,
            self.limit,
            self.current_page * self.limit,
            self.sort_by_vc,
        )
        if users is None:
            try:
                await interaction.followup.send(embed=_db_unavailable_embed(), ephemeral=True)
            except (discord.NotFound, discord.HTTPException):
                pass
            return
        if len(users) == self.limit:
            self.current_page += 1
            embed = await self.generate_embed(interaction.guild)
            try:
                await interaction.message.edit(embed=embed, view=self)
            except (discord.NotFound, discord.HTTPException):
                pass


class LevelSystemCommands(_LevelBaseCog):
    @app_commands.command(name="rank", description="Displays your rank or another user's rank.")
    @app_commands.guild_only()
    async def rank(self, interaction: discord.Interaction, user: discord.Member | None = None) -> None:
        await interaction.response.defer(thinking=True)

        target = user or interaction.user
        if target.bot:
            await interaction.followup.send("Bots do not have ranks.")
            return

        if not database.is_db_available(self.bot):
            try:
                await interaction.followup.send(embed=_db_unavailable_embed())
            except discord.NotFound:
                pass
            return

        user_data = await database.get_user_data(self.bot, interaction.guild_id, target.id)
        rank_pos = await database.get_user_rank(
            self.bot,
            interaction.guild_id,
            target.id,
            sort_by_vc=False,
        )
        if rank_pos is None:
            try:
                await interaction.followup.send(embed=_db_unavailable_embed())
            except discord.NotFound:
                pass
            return

        current_xp = user_data.get("xp", 0)
        level = level_from_xp(current_xp)
        next_level_xp = xp_for_level(level + 1)

        avatar_bytes = await target.display_avatar.replace(size=512, static_format="png").read()
        image_bytes = await asyncio.to_thread(
            image_gen.generate_rank_card,
            target.display_name,
            avatar_bytes,
            level,
            current_xp,
            next_level_xp,
            rank_pos,
        )

        file = discord.File(fp=image_bytes, filename="rank.webp")
        try:
            await interaction.followup.send(file=file)
        except discord.NotFound:
            pass

    @app_commands.command(name="leaderboard", description="Displays the server leaderboard.")
    @app_commands.guild_only()
    async def leaderboard(
        self,
        interaction: discord.Interaction,
        page: int = 1,
        voice_lb: bool = False,
    ) -> None:
        await interaction.response.defer(thinking=True)

        view = LeaderboardPaginationView(self.bot, interaction.guild_id, voice_lb)
        view.current_page = max(0, page - 1)

        embed = await view.generate_embed(interaction.guild)
        try:
            await interaction.followup.send(embed=embed, view=view)
        except discord.NotFound:
            pass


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
        if show_stats:
            await interaction.response.defer(ephemeral=True)
            if not database.is_db_available(self.bot):
                try:
                    await interaction.followup.send(embed=_db_unavailable_embed(), ephemeral=True)
                except discord.NotFound:
                    pass
                return

            config = await database.get_guild_config(self.bot, interaction.guild_id)

            embed = discord.Embed(title="Level System Configuration", color=discord.Color.green())
            embed.add_field(name="Text Cooldown", value=f"{config.get('text_cooldown')}s")
            embed.add_field(name="Reaction Cooldown", value=f"{config.get('reaction_cooldown')}s")
            embed.add_field(name="VC XP Enabled", value=str(config.get("vc_xp_enabled")))
            embed.add_field(name="VC XP Rate", value=f"{config.get('vc_xp_per_minute')} XP/min")
            embed.add_field(name="Spam Min Length", value=str(config.get("spam_min_length")))
            embed.add_field(
                name="Blacklisted Channels",
                value=str(len(config.get("spam_channels_blacklist", []))),
            )
            embed.add_field(name="Role Rewards", value=str(len(config.get("role_rewards", {}))))

            lvl_up_chan = config.get("level_up_channel")
            embed.add_field(
                name="Level-Up Channel",
                value=f"<#{lvl_up_chan}>" if lvl_up_chan else "Not Set",
            )

            try:
                await interaction.followup.send(embed=embed, ephemeral=True)
            except discord.NotFound:
                pass
        else:
            await interaction.response.send_modal(ConfigPasswordModal(self.bot, interaction.user.id))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LevelSystemCommands(bot))
    await bot.add_cog(BotConfigCommand(bot))
