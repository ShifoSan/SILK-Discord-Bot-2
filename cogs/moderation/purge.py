from datetime import timedelta
import re

import discord
from discord import app_commands

from cogs.moderation._utils.base import ModCog
from cogs.moderation._utils.db import log_case
from cogs.moderation._utils.emojis import e, get_emojis
from cogs.moderation._utils.helpers import audit_reason
from cogs.moderation._utils.ui import COLOR_INFO, ModActionCard

URL_RE = re.compile(r"https?://\S+", re.I)


class Purge(ModCog):
    @app_commands.command(name="purge", description="Delete a number of messages with optional filters")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.describe(
        amount="Number of messages to delete (1-100)",
        user="Filter by a specific user",
        role="Filter by a specific role",
        only_users="Only delete messages from non-bot users",
        only_bots="Only delete messages from bots",
        has_link="Only delete messages containing a link",
        contains="Only delete messages containing this text (case-insensitive)",
        ignore_pinned="Skip pinned messages (default: True)",
        silent="Only show the confirmation message to you",
    )
    async def purge(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 100],
        user: discord.Member | None = None,
        role: discord.Role | None = None,
        only_users: bool = False,
        only_bots: bool = False,
        has_link: bool = False,
        contains: str | None = None,
        ignore_pinned: bool = True,
        silent: bool = False,
    ) -> None:
        if only_users and only_bots:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ You cannot select both `only_users` and `only_bots`.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        if user and only_bots and not user.bot:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ You selected `only_bots` but provided a user who is not a bot.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        if user and only_users and user.bot:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ You selected `only_users` but provided a bot user.",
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

        channel = interaction.channel
        if channel is None or not hasattr(channel, "purge"):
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

        matched = 0
        contains_lower = contains.lower() if contains else None

        def check(m: discord.Message) -> bool:
            nonlocal matched
            if m.id >= interaction.id:
                return False
            if matched >= amount:
                return False
            if ignore_pinned and m.pinned:
                return False
            if user and m.author.id != user.id:
                return False
            if role and (not isinstance(m.author, discord.Member) or role not in m.author.roles):
                return False
            if only_users and m.author.bot:
                return False
            if only_bots and not m.author.bot:
                return False
            if has_link and not URL_RE.search(m.content):
                return False
            if contains_lower is not None and contains_lower not in m.content.lower():
                return False
            matched += 1
            return True

        filters_active = any((user, role, only_users, only_bots, has_link, contains_lower is not None))
        scan_limit = min(amount * 5, 300) if (filters_active or ignore_pinned) else amount
        cutoff = discord.utils.utcnow() - timedelta(days=13, hours=23)

        try:
            # Start strictly before the command and keep oldest_first=False so discord.py scans newest-first even with `after`.
            deleted = await channel.purge(
                limit=scan_limit,
                check=check,
                before=discord.Object(id=interaction.id),
                after=cutoff,
                oldest_first=False,
                reason=audit_reason(interaction.user, f"Purge up to {amount} message(s)"),
            )
        except discord.Forbidden:
            await interaction.followup.send(
                embed=discord.Embed(
                    description="⛔ I do not have permission to manage messages or read message history here.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=f"⚠️ Failed to purge messages: {exc}",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        log_reason = f"Purged {len(deleted)} message(s) in #{channel}"
        guild = interaction.guild
        case_id = await log_case(
            self.bot,
            guild.id,
            action="purge",
            target_id=channel.id,
            mod_id=interaction.user.id,
            reason=log_reason,
        )

        purge_icon = e(emojis, "mod_purge", "🧹")
        guild_icon = guild.icon.url if guild and guild.icon else None
        card = ModActionCard(
            title=f"{purge_icon} Messages Purged",
            description=(
                f"Deleted **{len(deleted)}** message(s) in {channel.mention}.\n"
                f"**Moderator:** {interaction.user.mention}"
            ),
            accent_color=COLOR_INFO,
            thumbnail_url=guild_icon,
            case_id=case_id,
            extra_footer=[f"Scanned up to {scan_limit}"] if filters_active else None,
        )
        msg = await interaction.followup.send(view=card, wait=True)
        card.message = msg

        if not silent and msg is not None:
            try:
                await msg.delete(delay=5)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass


async def setup(bot) -> None:
    await bot.add_cog(Purge(bot))
