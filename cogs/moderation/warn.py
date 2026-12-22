import time
from datetime import datetime, timezone

import discord
from discord import app_commands, ui

from cogs.moderation._utils.base import ModCog
from cogs.moderation._utils.db import delete_case, get_warnings, is_db_available, log_case
from cogs.moderation._utils.emojis import e, get_emojis
from cogs.moderation._utils.helpers import check_hierarchy, try_dm_user
from cogs.moderation._utils.ui import COLOR_INFO, COLOR_UNBAN, COLOR_WARN, ModActionCard

_MAX_REASON_CHARS = 300
_MAX_LIST_CHARS = 3200
_DB_UNAVAILABLE_MSG = "⚠️ The database is currently unavailable. Please try again later."


def _error_embed(description: str) -> discord.Embed:
    return discord.Embed(description=description, color=discord.Color.red())


def _dm_status(emojis: dict[str, str], sent: bool) -> str:
    if sent:
        return f"{e(emojis, 'ui_dm_ok', '📬')} DM sent"
    return f"{e(emojis, 'ui_dm_fail', '📭')} DM failed"


def _format_warning_entry(doc: dict) -> str:
    case_id = doc.get("case_id", "?")
    mod_id = doc.get("mod_id")
    mod_text = f"<@{mod_id}>" if mod_id is not None else "Unknown"

    created_at = doc.get("created_at")
    if isinstance(created_at, datetime):
        dt = created_at if created_at.tzinfo is not None else created_at.replace(tzinfo=timezone.utc)
        ts_text = f"<t:{int(dt.timestamp())}:R>"
    else:
        ts_text = "Unknown time"

    raw_reason = " ".join(str(doc.get("reason") or "No reason provided").splitlines()).strip()
    if not raw_reason:
        raw_reason = "No reason provided"
    if len(raw_reason) > _MAX_REASON_CHARS:
        raw_reason = raw_reason[: _MAX_REASON_CHARS - 1] + "…"

    return f"**Case #{case_id}** • {ts_text} • By {mod_text}\n> {raw_reason}"


def _build_warnings_list(warnings: list[dict]) -> tuple[str, int]:
    if not warnings:
        return "No warnings found for this user.", 0

    lines: list[str] = []
    used = 0
    for idx, doc in enumerate(warnings):
        entry = _format_warning_entry(doc)
        sep_len = 2 if lines else 0
        if lines and used + sep_len + len(entry) > _MAX_LIST_CHARS:
            remaining = len(warnings) - idx
            lines.append(f"*…and {remaining} more warning(s) not shown.*")
            return "\n\n".join(lines), remaining
        if not lines and len(entry) > _MAX_LIST_CHARS:
            entry = entry[: _MAX_LIST_CHARS - 1] + "…"
        lines.append(entry)
        used += sep_len + len(entry)

    return "\n\n".join(lines), 0


class Warn(ModCog):
    """Slash commands to issue, view, and remove member warnings."""

    @app_commands.command(name="warn", description="Issue a persistent warning to a member.")
    @app_commands.describe(
        user="Member to warn",
        reason="Reason for the warning",
        silent="Only show the response to you",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def warn(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        reason: str | None = None,
        silent: bool = False,
    ) -> None:
        if not await check_hierarchy(interaction, user):
            return

        if not is_db_available(self.bot):
            await interaction.response.send_message(
                embed=_error_embed(_DB_UNAVAILABLE_MSG),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=silent)
        emojis = await get_emojis(self.bot)
        guild = interaction.guild
        display_reason = reason or "No reason provided"

        case_id = await log_case(
            self.bot,
            guild.id,
            "warn",
            user.id,
            interaction.user.id,
            reason,
        )
        if case_id is None:
            await interaction.followup.send(
                embed=_error_embed(
                    "⚠️ The database is unavailable and the warning could not be saved."
                ),
                ephemeral=True,
            )
            return

        dm_sent = await try_dm_user(user, guild.name, "Warned", reason)
        guild_id = guild.id
        target_id = user.id
        target_mention = user.mention
        target_avatar = user.display_avatar.url

        async def _undo_warn(btn_interaction: discord.Interaction) -> None:
            await btn_interaction.response.defer(thinking=True, ephemeral=silent)
            deleted = await delete_case(self.bot, guild_id, case_id, action="warn")
            if deleted is None:
                msg = (
                    _DB_UNAVAILABLE_MSG
                    if not is_db_available(self.bot)
                    else f"⚠️ Warning Case **#{case_id}** was not found or could not be removed."
                )
                try:
                    await btn_interaction.followup.send(embed=_error_embed(msg), ephemeral=True)
                except (discord.Forbidden, discord.HTTPException):
                    pass
                return

            undo_card = ModActionCard(
                title=f"{e(emojis, 'mod_undo', '↩️')} Warning Removed",
                description=(
                    f"**Target:** {target_mention} (`{target_id}`)\n"
                    f"**Removed Case:** #{case_id}\n"
                    f"**By:** {btn_interaction.user.mention}"
                ),
                accent_color=COLOR_UNBAN,
                thumbnail_url=target_avatar,
                reason=deleted.get("reason") or "No reason provided",
                reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
            )
            try:
                undo_card.message = await btn_interaction.followup.send(view=undo_card, wait=True)
            except (discord.Forbidden, discord.HTTPException):
                pass

        card = ModActionCard(
            title=f"{e(emojis, 'mod_warn', '⚠️')} User Warned",
            description=f"**Target:** {target_mention} (`{target_id}`)",
            accent_color=COLOR_WARN,
            thumbnail_url=target_avatar,
            reason=display_reason,
            reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
            dm_status=_dm_status(emojis, dm_sent),
            case_id=case_id,
            moderator_id=interaction.user.id,
            undo_label="Undo (Remove Warning)",
            undo_emoji=e(emojis, "mod_undo", "↩️"),
            undo_permission="moderate_members",
            undo_callback=_undo_warn,
        )
        card.message = await interaction.followup.send(view=card, wait=True)

    @app_commands.command(name="warnings", description="View a user's warnings in this server.")
    @app_commands.describe(user="User whose warnings to inspect")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def warnings(
        self,
        interaction: discord.Interaction,
        user: discord.User,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                embed=_error_embed("⛔ This command can only be used in a server."),
                ephemeral=True,
            )
            return

        if not is_db_available(self.bot):
            await interaction.response.send_message(
                embed=_error_embed(_DB_UNAVAILABLE_MSG),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=True)
        emojis = await get_emojis(self.bot)
        warning_docs = await get_warnings(self.bot, interaction.guild.id, user.id)
        if warning_docs is None:
            await interaction.followup.send(embed=_error_embed(_DB_UNAVAILABLE_MSG), ephemeral=True)
            return

        list_body, omitted = _build_warnings_list(warning_docs)
        total = len(warning_docs)
        plural = "s" if total != 1 else ""
        truncated_note = f" (showing {total - omitted})" if omitted else ""

        header = f"### {e(emojis, 'mod_warn', '⚠️')} Warnings\n**User:** {user.mention} (`{user.id}`)"
        footer = f"-# {total} total warning{plural}{truncated_note} • <t:{int(time.time())}:R>"

        view = ui.LayoutView(timeout=None)
        container = ui.Container(accent_color=COLOR_WARN if warning_docs else COLOR_INFO)
        container.add_item(
            ui.Section(
                ui.TextDisplay(header),
                accessory=ui.Thumbnail(user.display_avatar.url),
            )
        )
        container.add_item(ui.Separator())
        container.add_item(ui.TextDisplay(list_body))
        container.add_item(ui.Separator())
        container.add_item(ui.TextDisplay(footer))
        view.add_item(container)

        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="delwarn", description="Delete a warning by its case ID.")
    @app_commands.describe(case_id="Positive case ID of the warning to delete")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def delwarn(
        self,
        interaction: discord.Interaction,
        case_id: app_commands.Range[int, 1, 2147483647],
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                embed=_error_embed("⛔ This command can only be used in a server."),
                ephemeral=True,
            )
            return

        if case_id < 1:
            await interaction.response.send_message(
                embed=_error_embed("⛔ Case ID must be a positive integer."),
                ephemeral=True,
            )
            return

        if not is_db_available(self.bot):
            await interaction.response.send_message(
                embed=_error_embed(_DB_UNAVAILABLE_MSG),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=True)
        emojis = await get_emojis(self.bot)
        deleted = await delete_case(self.bot, interaction.guild.id, case_id, action="warn")
        if deleted is None:
            msg = (
                _DB_UNAVAILABLE_MSG
                if not is_db_available(self.bot)
                else f"⚠️ No warning with Case **#{case_id}** was found (or it could not be deleted)."
            )
            await interaction.followup.send(embed=_error_embed(msg), ephemeral=True)
            return

        target_id = deleted.get("user_id") or deleted.get("target_id")
        target_text = f"<@{target_id}> (`{target_id}`)" if target_id is not None else "Unknown user"

        card = ModActionCard(
            title=f"{e(emojis, 'ui_shield', '🛡️')} Warning Deleted",
            description=f"**Target:** {target_text}\n**Deleted Case:** #{case_id}",
            accent_color=COLOR_UNBAN,
            reason=deleted.get("reason") or "No reason provided",
            reason_prefix=f"{e(emojis, 'ui_reason', '📝')} ",
            case_id=case_id,
        )
        card.message = await interaction.followup.send(view=card, ephemeral=True, wait=True)


async def setup(bot) -> None:
    await bot.add_cog(Warn(bot))
