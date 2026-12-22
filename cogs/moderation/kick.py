import discord
from discord import app_commands

from cogs.moderation._utils.base import ModCog
from cogs.moderation._utils.db import log_case
from cogs.moderation._utils.emojis import e, get_emojis
from cogs.moderation._utils.helpers import audit_reason, check_hierarchy, try_dm_user
from cogs.moderation._utils.ui import COLOR_WARN, ModActionCard


class Kick(ModCog):
    @app_commands.command(name="kick", description="Kick a user from the server")
    @app_commands.guild_only()
    @app_commands.default_permissions(kick_members=True)
    @app_commands.checks.has_permissions(kick_members=True)
    @app_commands.describe(
        user="The user to kick",
        reason="The reason for the kick",
        silent="Only show the response to you",
    )
    async def kick(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        reason: str | None = None,
        silent: bool = False,
    ) -> None:
        if not await check_hierarchy(interaction, user):
            return

        await interaction.response.defer(thinking=True, ephemeral=silent)
        emojis = await get_emojis(self.bot)
        guild = interaction.guild

        dm_sent = await try_dm_user(user, guild.name, "Kicked", reason)
        dm_status = (
            f"{e(emojis, 'ui_dm_ok', '📩')} DM Sent"
            if dm_sent
            else f"{e(emojis, 'ui_dm_fail', '🚫')} DM Closed"
        )

        try:
            await user.kick(reason=audit_reason(interaction.user, reason))
        except discord.Forbidden:
            await interaction.followup.send(
                embed=discord.Embed(
                    description="❌ I do not have permission to kick this user.",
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

        case_id = await log_case(
            self.bot,
            guild.id,
            "kick",
            user.id,
            interaction.user.id,
            reason,
        )

        card = ModActionCard(
            title=f"{e(emojis, 'mod_kick', '👢')} User Kicked",
            description=f"{user.mention} (**{user}**, `{user.id}`) has been kicked by {interaction.user.mention}.",
            accent_color=COLOR_WARN,
            thumbnail_url=user.display_avatar.url,
            reason=reason or None,
            reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
            dm_status=dm_status,
            case_id=case_id,
        )
        msg = await interaction.followup.send(view=card, wait=True)
        card.message = msg


async def setup(bot) -> None:
    await bot.add_cog(Kick(bot))
