import discord
from discord import app_commands

from cogs.moderation._utils.base import ModCog
from cogs.moderation._utils.db import log_case, pop_lock_overwrite, save_lock_overwrite
from cogs.moderation._utils.emojis import e, get_emojis
from cogs.moderation._utils.helpers import audit_reason
from cogs.moderation._utils.ui import COLOR_INFO, COLOR_UNBAN, ModActionCard


def _perm_state_label(value: bool | None) -> str:
    if value is True:
        return "Allow"
    if value is False:
        return "Deny"
    return "Inherit"


class Lock(ModCog):
    @app_commands.command(name="lock", description="Lock a text channel for @everyone")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.describe(
        channel="Channel to lock (defaults to the current channel)",
        reason="Reason for locking the channel",
        silent="Only show the confirmation message to you",
    )
    async def lock(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        reason: str | None = None,
        silent: bool = False,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ This command can only be used in a server.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        target_channel = channel or interaction.channel
        if not isinstance(target_channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ This command only supports standard text channels.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        default_role = guild.default_role
        overwrite = target_channel.overwrites_for(default_role)
        if overwrite.send_messages is False:
            emojis = await get_emojis(self.bot)
            lock_icon = e(emojis, "mod_lock", "🔒")
            await interaction.response.send_message(
                embed=discord.Embed(
                    description=f"{lock_icon} {target_channel.mention} is already locked.",
                    color=discord.Color.orange(),
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=silent)
        emojis = await get_emojis(self.bot)
        lock_icon = e(emojis, "mod_lock", "🔒")
        reason_icon = e(emojis, "ui_reason", "📝")

        saved = await save_lock_overwrite(
            self.bot,
            guild.id,
            target_channel.id,
            overwrite.send_messages,
        )
        overwrite.send_messages = False

        try:
            await target_channel.set_permissions(
                default_role,
                overwrite=overwrite,
                reason=audit_reason(interaction.user, reason),
            )
        except discord.Forbidden:
            if saved:
                await pop_lock_overwrite(self.bot, guild.id, target_channel.id)
            await interaction.followup.send(
                embed=discord.Embed(
                    description="⛔ I do not have permission to manage channel permissions.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            if saved:
                await pop_lock_overwrite(self.bot, guild.id, target_channel.id)
            await interaction.followup.send(
                embed=discord.Embed(
                    description=f"⚠️ Failed to lock channel: {exc}",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        case_id = await log_case(
            self.bot,
            guild.id,
            action="lock",
            target_id=target_channel.id,
            mod_id=interaction.user.id,
            reason=reason,
        )

        guild_icon = guild.icon.url if guild and guild.icon else None
        card = ModActionCard(
            title=f"{lock_icon} Channel Locked",
            description=(
                f"{target_channel.mention} has been locked for **@everyone**.\n"
                f"**Moderator:** {interaction.user.mention}"
            ),
            accent_color=COLOR_INFO,
            thumbnail_url=guild_icon,
            reason=reason or "No reason provided",
            reason_prefix=f"{reason_icon} " if reason_icon else "",
            case_id=case_id,
            extra_footer=["Previous overwrite not saved"] if not saved else None,
        )
        msg = await interaction.followup.send(view=card, wait=True)
        card.message = msg

    @app_commands.command(name="unlock", description="Unlock a text channel and restore @everyone permissions")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.describe(
        channel="Channel to unlock (defaults to the current channel)",
        reason="Reason for unlocking the channel",
        silent="Only show the confirmation message to you",
    )
    async def unlock(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        reason: str | None = None,
        silent: bool = False,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ This command can only be used in a server.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        target_channel = channel or interaction.channel
        if not isinstance(target_channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ This command only supports standard text channels.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=silent)
        emojis = await get_emojis(self.bot)
        unlock_icon = e(emojis, "mod_unlock", "🔓")
        reason_icon = e(emojis, "ui_reason", "📝")
        guild = interaction.guild
        default_role = guild.default_role

        found, prev_send = await pop_lock_overwrite(self.bot, guild.id, target_channel.id)
        overwrite = target_channel.overwrites_for(default_role)
        overwrite.send_messages = prev_send if found else None

        try:
            await target_channel.set_permissions(
                default_role,
                overwrite=None if overwrite.is_empty() else overwrite,
                reason=audit_reason(interaction.user, reason),
            )
        except discord.Forbidden:
            if found:
                await save_lock_overwrite(self.bot, guild.id, target_channel.id, prev_send)
            await interaction.followup.send(
                embed=discord.Embed(
                    description="⛔ I do not have permission to manage channel permissions.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            if found:
                await save_lock_overwrite(self.bot, guild.id, target_channel.id, prev_send)
            await interaction.followup.send(
                embed=discord.Embed(
                    description=f"⚠️ Failed to unlock channel: {exc}",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        case_id = await log_case(
            self.bot,
            guild.id,
            action="unlock",
            target_id=target_channel.id,
            mod_id=interaction.user.id,
            reason=reason,
        )

        restore_note = (
            f"Restored previous overwrite (`{_perm_state_label(prev_send)}`)."
            if found
            else "No saved overwrite found; reset to `Inherit`."
        )
        guild_icon = guild.icon.url if guild and guild.icon else None
        card = ModActionCard(
            title=f"{unlock_icon} Channel Unlocked",
            description=(
                f"{target_channel.mention} has been unlocked for **@everyone**.\n"
                f"{restore_note}\n"
                f"**Moderator:** {interaction.user.mention}"
            ),
            accent_color=COLOR_UNBAN,
            thumbnail_url=guild_icon,
            reason=reason or "No reason provided",
            reason_prefix=f"{reason_icon} " if reason_icon else "",
            case_id=case_id,
        )
        msg = await interaction.followup.send(view=card, wait=True)
        card.message = msg


async def setup(bot) -> None:
    await bot.add_cog(Lock(bot))
