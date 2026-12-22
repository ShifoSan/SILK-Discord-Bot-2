import discord
from discord import app_commands

from cogs.moderation._utils.base import ModCog
from cogs.moderation._utils.db import log_case
from cogs.moderation._utils.emojis import e, get_emojis
from cogs.moderation._utils.helpers import audit_reason
from cogs.moderation._utils.ui import COLOR_INFO, ModActionCard


class Slowmode(ModCog):
    @app_commands.command(name="slowmode", description="Set the slowmode delay for this channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.describe(
        seconds="Seconds of delay (0 to disable, max 21600)",
        reason="Reason for updating slowmode",
        silent="Only show the confirmation message to you",
    )
    async def slowmode(
        self,
        interaction: discord.Interaction,
        seconds: app_commands.Range[int, 0, 21600],
        reason: str | None = None,
        silent: bool = False,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ This command can only be used in a server.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        channel = interaction.channel
        if channel is None or not hasattr(channel, "edit"):
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ This command cannot be used in this channel.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=silent)
        emojis = await get_emojis(self.bot)

        try:
            await channel.edit(
                slowmode_delay=seconds,
                reason=audit_reason(interaction.user, reason),
            )
        except discord.Forbidden:
            await interaction.followup.send(
                embed=discord.Embed(
                    description="⛔ I do not have permission to manage channels.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=f"⚠️ Failed to update slowmode: {exc}",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        guild = interaction.guild
        case_id = await log_case(
            self.bot,
            guild.id,
            action="slowmode",
            target_id=channel.id,
            mod_id=interaction.user.id,
            reason=reason,
            duration=f"{seconds}s",
        )

        icon = e(emojis, "mod_slowmode", "⏱️")
        reason_icon = e(emojis, "ui_reason", "📝")
        guild_icon = guild.icon.url if guild and guild.icon else None
        status_text = (
            f"Slowmode **disabled** in {channel.mention}."
            if seconds == 0
            else f"Slowmode set to **{seconds}s** in {channel.mention}."
        )
        card = ModActionCard(
            title=f"{icon} Slowmode Updated",
            description=f"{status_text}\n**Moderator:** {interaction.user.mention}",
            accent_color=COLOR_INFO,
            thumbnail_url=guild_icon,
            reason=reason or "No reason provided",
            reason_prefix=f"{reason_icon} " if reason_icon else "",
            case_id=case_id,
        )
        msg = await interaction.followup.send(view=card, wait=True)
        card.message = msg


async def setup(bot) -> None:
    await bot.add_cog(Slowmode(bot))
