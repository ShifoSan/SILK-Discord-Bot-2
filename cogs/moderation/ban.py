import discord
from discord import app_commands

from cogs.moderation._utils.base import ModCog
from cogs.moderation._utils.db import log_case
from cogs.moderation._utils.emojis import e, get_emojis
from cogs.moderation._utils.helpers import (
    audit_reason,
    check_hierarchy,
    invalidate_ban_cache,
    try_dm_user,
)
from cogs.moderation._utils.ui import COLOR_BAN, COLOR_UNBAN, ModActionCard


class Ban(ModCog):
    @app_commands.command(name="ban", description="Ban or softban a user from the server")
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.choices(
        delete_messages=[
            app_commands.Choice(name="None", value=0),
            app_commands.Choice(name="1 Hour", value=3600),
            app_commands.Choice(name="24 Hours", value=86400),
            app_commands.Choice(name="7 Days", value=604800),
        ]
    )
    @app_commands.describe(
        user="The user to ban (supports users outside the server)",
        reason="The reason for the ban",
        delete_messages="How much of the user's message history to delete",
        softban="Ban and immediately unban to clear messages without keeping the ban",
        silent="Only show the response to you",
    )
    async def ban(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        reason: str | None = None,
        delete_messages: app_commands.Choice[int] | None = None,
        softban: bool = False,
        silent: bool = False,
    ) -> None:
        guild = interaction.guild
        member = (
            guild.get_member(user.id) or (user if isinstance(user, discord.Member) else None)
            if guild is not None
            else None
        )
        if not await check_hierarchy(interaction, member or user):
            return

        await interaction.response.defer(thinking=True, ephemeral=silent)
        emojis = await get_emojis(self.bot)
        delete_seconds = delete_messages.value if delete_messages is not None else 0
        action_label = "Softbanned" if softban else "Banned"

        if member is not None:
            dm_sent = await try_dm_user(member, guild.name, action_label, reason)
            dm_status = (
                f"{e(emojis, 'ui_dm_ok', '📩')} DM Sent"
                if dm_sent
                else f"{e(emojis, 'ui_dm_fail', '🚫')} DM Closed"
            )
        else:
            dm_status = "Hackban (no DM)"

        formatted_reason = audit_reason(interaction.user, reason)
        banned = False
        try:
            await guild.ban(user, reason=formatted_reason, delete_message_seconds=delete_seconds)
            banned = True
            if softban:
                await guild.unban(user, reason=formatted_reason)
        except discord.Forbidden:
            if banned:
                invalidate_ban_cache(guild.id)
            err_msg = (
                "❌ The user was banned, but I do not have permission to complete the softban unban."
                if banned
                else "❌ I do not have permission to ban this user."
            )
            await interaction.followup.send(
                embed=discord.Embed(description=err_msg, color=discord.Color.red()),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            if banned:
                invalidate_ban_cache(guild.id)
            err_msg = (
                f"❌ The user was banned, but the softban unban failed: {exc}"
                if banned
                else f"❌ An error occurred: {exc}"
            )
            await interaction.followup.send(
                embed=discord.Embed(description=err_msg, color=discord.Color.red()),
                ephemeral=True,
            )
            return

        invalidate_ban_cache(guild.id)
        case_id = await log_case(
            self.bot,
            guild.id,
            "softban" if softban else "ban",
            user.id,
            interaction.user.id,
            reason,
        )

        undo_callback = None
        if not softban:
            async def undo_ban(btn_interaction: discord.Interaction) -> None:
                await btn_interaction.response.defer(thinking=True, ephemeral=silent)
                undo_reason = f"Undo of Case #{case_id}" if case_id is not None else "Undo ban"
                try:
                    await guild.unban(user, reason=audit_reason(btn_interaction.user, undo_reason))
                except discord.NotFound:
                    await btn_interaction.followup.send(
                        embed=discord.Embed(
                            description="ℹ️ This user is no longer banned.",
                            color=discord.Color.orange(),
                        ),
                        ephemeral=True,
                    )
                    return
                except discord.Forbidden:
                    await btn_interaction.followup.send(
                        embed=discord.Embed(
                            description="❌ I do not have permission to unban this user.",
                            color=discord.Color.red(),
                        ),
                        ephemeral=True,
                    )
                    return
                except discord.HTTPException as exc:
                    await btn_interaction.followup.send(
                        embed=discord.Embed(
                            description=f"❌ Failed to unban user: {exc}",
                            color=discord.Color.red(),
                        ),
                        ephemeral=True,
                    )
                    return

                invalidate_ban_cache(guild.id)
                undo_case_id = await log_case(
                    self.bot,
                    guild.id,
                    "unban",
                    user.id,
                    btn_interaction.user.id,
                    undo_reason,
                )
                undo_card = ModActionCard(
                    title=f"{e(emojis, 'mod_unban', '✅')} User Unbanned",
                    description=f"{user.mention} (**{user}**, `{user.id}`) has been unbanned by {btn_interaction.user.mention}.",
                    accent_color=COLOR_UNBAN,
                    thumbnail_url=user.display_avatar.url,
                    reason=undo_reason,
                    reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
                    case_id=undo_case_id,
                )
                try:
                    undo_msg = await btn_interaction.followup.send(view=undo_card, wait=True)
                    undo_card.message = undo_msg
                except (discord.Forbidden, discord.HTTPException):
                    pass

            undo_callback = undo_ban

        extra_footer = (
            [f"Purged {delete_messages.name}"]
            if delete_seconds > 0 and delete_messages is not None
            else None
        )
        card = ModActionCard(
            title=f"{e(emojis, 'mod_ban', '🔨')} {'User Softbanned' if softban else 'User Banned'}",
            description=f"{user.mention} (**{user}**, `{user.id}`) has been {'softbanned' if softban else 'banned'} by {interaction.user.mention}.",
            accent_color=COLOR_BAN,
            thumbnail_url=user.display_avatar.url,
            reason=reason or None,
            reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
            dm_status=dm_status,
            case_id=case_id,
            extra_footer=extra_footer,
            moderator_id=interaction.user.id,
            undo_label="Undo (Unban)",
            undo_emoji=e(emojis, "mod_undo", "↩️"),
            undo_permission="ban_members",
            undo_callback=undo_callback,
        )
        msg = await interaction.followup.send(view=card, wait=True)
        card.message = msg


async def setup(bot) -> None:
    await bot.add_cog(Ban(bot))
