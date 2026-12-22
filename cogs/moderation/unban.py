import re

import discord
from discord import app_commands

from cogs.moderation._utils.base import ModCog
from cogs.moderation._utils.db import log_case
from cogs.moderation._utils.emojis import e, get_emojis
from cogs.moderation._utils.helpers import (
    audit_reason,
    get_cached_bans,
    invalidate_ban_cache,
)
from cogs.moderation._utils.ui import COLOR_UNBAN, ModActionCard

_USER_ID_RE = re.compile(r"^(?:<@!?(\d+)>|(\d+))$")
_MAX_SNOWFLAKE = (1 << 64) - 1


def _parse_user_id(raw: str) -> int | None:
    match = _USER_ID_RE.fullmatch(raw.strip())
    if match is None:
        return None
    user_int = int(match.group(1) or match.group(2))
    if not (0 < user_int <= _MAX_SNOWFLAKE):
        return None
    return user_int


class Unban(ModCog):
    @app_commands.command(name="unban", description="Unban a user by their ID")
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.describe(
        user_id="The ID of the user to unban",
        reason="The reason for the unban",
        silent="Only show the response to you",
    )
    async def unban(
        self,
        interaction: discord.Interaction,
        user_id: str,
        reason: str | None = None,
        silent: bool = False,
    ) -> None:
        user_int = _parse_user_id(user_id)
        if user_int is None:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="❌ Invalid User ID format.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        if interaction.guild is None:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ This command can only be used in a server.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=silent)
        emojis = await get_emojis(self.bot)
        guild = interaction.guild

        try:
            ban_entry = await guild.fetch_ban(discord.Object(id=user_int))
            await guild.unban(ban_entry.user, reason=audit_reason(interaction.user, reason))
        except discord.NotFound:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=f"❌ User `{user_int}` is not banned in this server.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return
        except discord.Forbidden:
            await interaction.followup.send(
                embed=discord.Embed(
                    description="❌ I do not have permission to unban users.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=f"❌ An error occurred: {exc}",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        invalidate_ban_cache(guild.id)
        case_id = await log_case(
            self.bot,
            guild.id,
            "unban",
            ban_entry.user.id,
            interaction.user.id,
            reason,
        )

        card = ModActionCard(
            title=f"{e(emojis, 'mod_unban', '✅')} User Unbanned",
            description=f"{ban_entry.user.mention} (**{ban_entry.user}**, `{ban_entry.user.id}`) has been unbanned by {interaction.user.mention}.",
            accent_color=COLOR_UNBAN,
            thumbnail_url=ban_entry.user.display_avatar.url,
            reason=reason or None,
            reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
            case_id=case_id,
        )
        msg = await interaction.followup.send(view=card, wait=True)
        card.message = msg

    @unban.autocomplete("user_id")
    async def user_id_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        try:
            bans = await get_cached_bans(interaction.guild)
        except (discord.Forbidden, discord.HTTPException):
            return []
        query = current.strip().lower()
        return [
            app_commands.Choice(name=label[:100], value=str(uid))
            for uid, label in bans
            if query in label.lower()
        ][:25]


async def setup(bot) -> None:
    await bot.add_cog(Unban(bot))
