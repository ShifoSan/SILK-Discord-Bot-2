import discord
from discord import app_commands
from discord.utils import utcnow

from cogs.moderation._utils.base import ModCog
from cogs.moderation._utils.db import log_case
from cogs.moderation._utils.emojis import e, get_emojis
from cogs.moderation._utils.helpers import audit_reason, check_hierarchy, parse_duration, try_dm_user
from cogs.moderation._utils.ui import COLOR_INFO, COLOR_UNBAN, COLOR_WARN, ModActionCard


def _error_embed(description: str) -> discord.Embed:
    return discord.Embed(description=description, color=discord.Color.red())


def _dm_status(emojis: dict[str, str], sent: bool) -> str:
    if sent:
        return f"{e(emojis, 'ui_dm_ok', '📬')} DM sent"
    return f"{e(emojis, 'ui_dm_fail', '📭')} DM failed"


class Timeout(ModCog):
    """Slash commands to apply and remove member timeouts."""

    @app_commands.command(name="timeout", description="Temporarily time out a member.")
    @app_commands.describe(
        user="Member to time out",
        duration="Duration such as 10m, 2h, 1d, or 1d12h (max 28d)",
        reason="Reason for the timeout",
        silent="Only show the response to you",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def timeout(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        duration: str,
        reason: str | None = None,
        silent: bool = False,
    ) -> None:
        if not await check_hierarchy(interaction, user):
            return

        if bool(getattr(getattr(user, "guild_permissions", None), "administrator", False)):
            await interaction.response.send_message(
                embed=_error_embed("⛔ Administrators cannot be timed out on Discord."),
                ephemeral=True,
            )
            return

        delta = parse_duration(duration)
        if delta is None:
            await interaction.response.send_message(
                embed=_error_embed(
                    "⛔ Invalid duration. Use units like `10s`, `5m`, `2h`, `1d`, or `1w` (max `28d`)."
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=silent)
        emojis = await get_emojis(self.bot)
        guild = interaction.guild
        duration_text = duration.strip()
        display_reason = reason or "No reason provided"

        dm_sent = await try_dm_user(user, guild.name, "Timed Out", reason, duration=duration_text)

        try:
            await user.timeout(delta, reason=audit_reason(interaction.user, reason))
        except discord.Forbidden:
            await interaction.followup.send(
                embed=_error_embed(
                    "⛔ I cannot time out this user (they may be an Administrator or I may be missing `Moderate Members`)."
                ),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(
                embed=_error_embed(f"⛔ Failed to time out {user.mention}: {exc.text or exc}"),
                ephemeral=True,
            )
            return

        case_id = await log_case(
            self.bot,
            guild.id,
            "timeout",
            user.id,
            interaction.user.id,
            reason,
            duration=duration_text,
        )
        expires_ts = int((utcnow() + delta).timestamp())
        target_id = user.id
        target_mention = user.mention
        target_avatar = user.display_avatar.url
        guild_id = guild.id
        undo_note = f"Undo timeout (Case #{case_id})" if case_id is not None else "Undo timeout"

        async def _undo_timeout(btn_interaction: discord.Interaction) -> None:
            await btn_interaction.response.defer(thinking=True, ephemeral=silent)
            try:
                await user.timeout(None, reason=audit_reason(btn_interaction.user, undo_note))
            except discord.Forbidden:
                await btn_interaction.followup.send(
                    embed=_error_embed("⛔ I do not have permission to remove this timeout."),
                    ephemeral=True,
                )
                return
            except discord.NotFound:
                await btn_interaction.followup.send(
                    embed=_error_embed("⛔ That user is no longer in this server."),
                    ephemeral=True,
                )
                return
            except discord.HTTPException as exc:
                await btn_interaction.followup.send(
                    embed=_error_embed(f"⛔ Failed to remove timeout: {exc.text or exc}"),
                    ephemeral=True,
                )
                return

            undo_case_id = await log_case(
                self.bot,
                guild_id,
                "untimeout",
                target_id,
                btn_interaction.user.id,
                undo_note,
            )
            undo_card = ModActionCard(
                title=f"{e(emojis, 'mod_undo', '↩️')} Timeout Undone",
                description=f"**Target:** {target_mention} (`{target_id}`)\n**By:** {btn_interaction.user.mention}",
                accent_color=COLOR_UNBAN,
                thumbnail_url=target_avatar,
                reason=undo_note,
                reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
                case_id=undo_case_id,
            )
            try:
                undo_card.message = await btn_interaction.followup.send(view=undo_card, wait=True)
            except (discord.Forbidden, discord.HTTPException):
                pass

        card = ModActionCard(
            title=f"{e(emojis, 'mod_timeout', '⏱️')} User Timed Out",
            description=(
                f"**Target:** {target_mention} (`{target_id}`)\n"
                f"**Duration:** `{duration_text}`\n"
                f"**Expires:** <t:{expires_ts}:R>"
            ),
            accent_color=COLOR_WARN,
            thumbnail_url=target_avatar,
            reason=display_reason,
            reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
            dm_status=_dm_status(emojis, dm_sent),
            case_id=case_id,
            moderator_id=interaction.user.id,
            undo_label="Undo (Remove Timeout)",
            undo_emoji=e(emojis, "mod_undo", "↩️"),
            undo_permission="moderate_members",
            undo_callback=_undo_timeout,
        )
        card.message = await interaction.followup.send(view=card, wait=True)

    @app_commands.command(name="untimeout", description="Remove a timeout from a member.")
    @app_commands.describe(
        user="Member to remove the timeout from",
        reason="Reason for removing the timeout",
        silent="Only show the response to you",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def untimeout(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        reason: str | None = None,
        silent: bool = False,
    ) -> None:
        if not await check_hierarchy(interaction, user):
            return

        if not user.is_timed_out():
            await interaction.response.send_message(
                embed=discord.Embed(
                    description=f"ℹ️ {user.mention} is not currently timed out.",
                    color=discord.Color(COLOR_INFO),
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=silent)
        emojis = await get_emojis(self.bot)

        guild = interaction.guild
        display_reason = reason or "No reason provided"
        dm_sent = await try_dm_user(user, guild.name, "Timeout Removed", reason)

        try:
            await user.timeout(None, reason=audit_reason(interaction.user, reason))
        except discord.Forbidden:
            await interaction.followup.send(
                embed=_error_embed("⛔ I do not have permission to remove this timeout."),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(
                embed=_error_embed(f"⛔ Failed to remove timeout for {user.mention}: {exc.text or exc}"),
                ephemeral=True,
            )
            return

        case_id = await log_case(
            self.bot,
            guild.id,
            "untimeout",
            user.id,
            interaction.user.id,
            reason,
        )
        card = ModActionCard(
            title=f"{e(emojis, 'ui_shield', '🛡️')} Timeout Removed",
            description=f"**Target:** {user.mention} (`{user.id}`)",
            accent_color=COLOR_UNBAN,
            thumbnail_url=user.display_avatar.url,
            reason=display_reason,
            reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
            dm_status=_dm_status(emojis, dm_sent),
            case_id=case_id,
        )
        card.message = await interaction.followup.send(view=card, wait=True)


async def setup(bot) -> None:
    await bot.add_cog(Timeout(bot))
