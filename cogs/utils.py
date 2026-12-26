import asyncio
import io
import logging
import math
import random
import time

import discord
import qrcode
from discord import app_commands
from discord.ext import commands
from qrcode.exceptions import DataOverflowError

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 2000
MAX_CHOOSE_LENGTH = 1900  # Leaves room for 'I choose: ****' within Discord's 2000-char limit.
MAX_POLL_QUESTION_LENGTH = 3800  # Keeps title + question + 2x1024 options + footer under 6000 chars.
MAX_EMBED_FIELD_VALUE = 1024
MAX_EMBED_TOTAL = 6000
MAX_QR_LENGTH = 2000
MAX_QR_UTF8_BYTES = 2953  # Version 40, ERROR_CORRECT_L byte-mode capacity.


def _format_permissions(permissions: list[str]) -> str:
    return ", ".join(perm.replace("_", " ").title() for perm in permissions)


def _format_unit(value: int, singular: str) -> str:
    suffix = "" if value == 1 else "s"
    return f"{value} {singular}{suffix}"


def _generate_qr_bytes(data: str) -> bytes:
    """Render a PNG QR code for ``data`` into bytes (run via ``asyncio.to_thread``)."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=10,
        border=4,
    )
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    try:
        img.save(buffer, "PNG")
        return buffer.getvalue()
    finally:
        buffer.close()
        pil_img = getattr(img, "_img", None)
        if pil_img is not None and hasattr(pil_img, "close"):
            pil_img.close()


async def _send_ephemeral_embed(
    interaction: discord.Interaction,
    description: str,
    color: discord.Color,
) -> None:
    embed = discord.Embed(description=description, color=color)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(
                embed=embed,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            await interaction.response.send_message(
                embed=embed,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
    except (discord.NotFound, discord.HTTPException):
        cmd_name = interaction.command.qualified_name if interaction.command else "unknown"
        logger.debug("Failed to deliver ephemeral embed for command '%s'", cmd_name)


class Utils(commands.Cog):
    """Status, info, RNG, and utility slash commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.start_time = time.monotonic()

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
        elif isinstance(err, app_commands.NoPrivateMessage):
            description = "⛔ This command can only be used in a server."
        elif isinstance(err, app_commands.CheckFailure):
            description = "⛔ You do not have permission to use this command here."
        else:
            logger.exception(
                "Unhandled error in utility command '%s'",
                cmd_name,
                exc_info=(type(err), err, err.__traceback__),
            )
            description = (
                "⚠️ Something went wrong while running this command. Please try again later."
            )

        await _send_ephemeral_embed(interaction, description, discord.Color.red())

    # --- Status & Info Commands ---

    @app_commands.command(name="ping", description="Check the bot's latency")
    async def ping(self, interaction: discord.Interaction) -> None:
        raw_latency = self.bot.latency
        if not math.isfinite(raw_latency) or raw_latency < 0:
            await interaction.response.send_message(
                "Pong! 🏓 Latency is currently unavailable (still connecting)."
            )
            return

        latency = round(raw_latency * 1000)
        await interaction.response.send_message(f"Pong! 🏓 ({latency} ms)")

    @app_commands.command(name="uptime", description="Check how long the bot has been online")
    async def uptime(self, interaction: discord.Interaction) -> None:
        total_seconds = max(0, int(time.monotonic() - self.start_time))

        days, remainder = divmod(total_seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)

        parts: list[str] = []
        if days > 0:
            parts.append(_format_unit(days, "day"))
        if hours > 0:
            parts.append(_format_unit(hours, "hour"))
        if minutes > 0:
            parts.append(_format_unit(minutes, "minute"))
        if seconds > 0:
            parts.append(_format_unit(seconds, "second"))

        time_str = ", ".join(parts) if parts else "0 seconds"
        await interaction.response.send_message(f"Online for: {time_str}")

    @app_commands.command(name="serverinfo", description="Display detailed server information")
    @app_commands.guild_only()
    async def serverinfo(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await _send_ephemeral_embed(
                interaction,
                "⛔ This command can only be used in a server.",
                discord.Color.red(),
            )
            return

        owner_value = (
            guild.owner.mention
            if guild.owner is not None
            else (f"<@{guild.owner_id}>" if guild.owner_id is not None else "Unknown")
        )
        member_count = (
            str(guild.member_count) if guild.member_count is not None else "Unknown"
        )
        created_value = (
            f"{discord.utils.format_dt(guild.created_at, 'F')} "
            f"({discord.utils.format_dt(guild.created_at, 'R')})"
        )

        embed = discord.Embed(
            title=f"Server Info: {guild.name}",
            color=discord.Color.teal(),
        )
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)

        embed.add_field(name="Server ID", value=f"`{guild.id}`", inline=True)
        embed.add_field(name="Owner", value=owner_value, inline=True)
        embed.add_field(name="Member Count", value=member_count, inline=True)
        embed.add_field(name="Created On", value=created_value, inline=False)

        await interaction.response.send_message(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name="userinfo", description="Display user information")
    @app_commands.describe(member="The user or member to get info for (defaults to you)")
    async def userinfo(
        self,
        interaction: discord.Interaction,
        member: discord.Member | discord.User | None = None,
    ) -> None:
        target = member or interaction.user

        embed = discord.Embed(
            title=f"User Info: {target.display_name}",
            color=discord.Color.teal(),
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        embed.add_field(name="User ID", value=f"`{target.id}`", inline=True)
        if isinstance(target, discord.Member):
            joined_value = (
                f"{discord.utils.format_dt(target.joined_at, 'F')} "
                f"({discord.utils.format_dt(target.joined_at, 'R')})"
                if target.joined_at is not None
                else "Unknown"
            )
            embed.add_field(name="Joined Server", value=joined_value, inline=True)
        created_value = (
            f"{discord.utils.format_dt(target.created_at, 'F')} "
            f"({discord.utils.format_dt(target.created_at, 'R')})"
        )
        embed.add_field(name="Account Created", value=created_value, inline=True)
        if isinstance(target, discord.Member):
            embed.add_field(name="Top Role", value=target.top_role.mention, inline=False)

        await interaction.response.send_message(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name="avatar", description="Get a user's avatar")
    @app_commands.describe(member="The user or member to get avatar for (defaults to you)")
    async def avatar(
        self,
        interaction: discord.Interaction,
        member: discord.Member | discord.User | None = None,
    ) -> None:
        target = member or interaction.user

        embed = discord.Embed(
            title=f"{target.display_name}'s Avatar",
            color=discord.Color.teal(),
        )
        embed.set_image(url=target.display_avatar.url)

        await interaction.response.send_message(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    # --- Fun Tools (RNG) ---

    @app_commands.command(name="roll", description="Roll a 6-sided die")
    async def roll(self, interaction: discord.Interaction) -> None:
        result = random.randint(1, 6)
        await interaction.response.send_message(f"🎲 You rolled a {result}!")

    @app_commands.command(name="choose", description="Randomly choose between two options")
    @app_commands.describe(
        choice1="The first option (1-1900 characters)",
        choice2="The second option (1-1900 characters)",
    )
    async def choose(
        self,
        interaction: discord.Interaction,
        choice1: app_commands.Range[str, 1, MAX_CHOOSE_LENGTH],
        choice2: app_commands.Range[str, 1, MAX_CHOOSE_LENGTH],
    ) -> None:
        first = choice1.strip()
        second = choice2.strip()
        if not first or not second:
            await _send_ephemeral_embed(
                interaction,
                "❌ Both choices must be non-empty.",
                discord.Color.red(),
            )
            return
        if len(first) > MAX_CHOOSE_LENGTH or len(second) > MAX_CHOOSE_LENGTH:
            await _send_ephemeral_embed(
                interaction,
                f"❌ Each choice must be at most {MAX_CHOOSE_LENGTH} characters.",
                discord.Color.red(),
            )
            return

        result = random.choice([first, second])
        await interaction.response.send_message(
            f"I choose: **{result}**",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    # --- Utility Tools ---

    @app_commands.command(name="poll", description="Create a simple poll with two options")
    @app_commands.describe(
        question="The poll question (1-3800 characters)",
        option_a="First option (1-1024 characters)",
        option_b="Second option (1-1024 characters)",
    )
    async def poll(
        self,
        interaction: discord.Interaction,
        question: app_commands.Range[str, 1, MAX_POLL_QUESTION_LENGTH],
        option_a: app_commands.Range[str, 1, MAX_EMBED_FIELD_VALUE],
        option_b: app_commands.Range[str, 1, MAX_EMBED_FIELD_VALUE],
    ) -> None:
        clean_question = question.strip()
        clean_a = option_a.strip()
        clean_b = option_b.strip()

        if not clean_question or not clean_a or not clean_b:
            await _send_ephemeral_embed(
                interaction,
                "❌ Question and both poll options must be non-empty.",
                discord.Color.red(),
            )
            return
        if len(clean_question) > MAX_POLL_QUESTION_LENGTH:
            await _send_ephemeral_embed(
                interaction,
                f"❌ Question cannot exceed {MAX_POLL_QUESTION_LENGTH} characters.",
                discord.Color.red(),
            )
            return
        if len(clean_a) > MAX_EMBED_FIELD_VALUE or len(clean_b) > MAX_EMBED_FIELD_VALUE:
            await _send_ephemeral_embed(
                interaction,
                f"❌ Each poll option cannot exceed {MAX_EMBED_FIELD_VALUE} characters.",
                discord.Color.red(),
            )
            return

        embed = discord.Embed(
            title="📊 Poll",
            description=clean_question,
            color=discord.Color.teal(),
        )
        embed.add_field(name="Option A 🇦", value=clean_a, inline=False)
        embed.add_field(name="Option B 🇧", value=clean_b, inline=False)
        embed.set_footer(text=f"Poll started by {interaction.user.display_name}")

        if len(embed) > MAX_EMBED_TOTAL:
            await _send_ephemeral_embed(
                interaction,
                f"❌ Poll content exceeds Discord's {MAX_EMBED_TOTAL}-character embed limit.",
                discord.Color.red(),
            )
            return

        await interaction.response.defer(thinking=True)
        message = await interaction.followup.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
            wait=True,
        )

        for emoji in ("🇦", "🇧"):
            try:
                await message.add_reaction(emoji)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning(
                    "Failed to add poll reaction %r in channel %s: %s",
                    emoji,
                    interaction.channel_id,
                    exc,
                )
                await _send_ephemeral_embed(
                    interaction,
                    "⚠️ Poll was posted, but I couldn't add the reaction options "
                    "(I may be missing **Add Reactions** or **Read Message History** permissions, "
                    "or the message was deleted).",
                    discord.Color.orange(),
                )
                break

    @app_commands.command(name="qr", description="Generate a QR code for a URL")
    @app_commands.describe(url="The URL or text to encode (1-2000 characters)")
    async def qr(
        self,
        interaction: discord.Interaction,
        url: app_commands.Range[str, 1, MAX_QR_LENGTH],
    ) -> None:
        stripped = url.strip()
        if not stripped:
            await _send_ephemeral_embed(
                interaction,
                "❌ Please provide non-empty text or a URL for the QR code.",
                discord.Color.red(),
            )
            return
        if len(stripped) > MAX_QR_LENGTH:
            await _send_ephemeral_embed(
                interaction,
                f"❌ Input cannot exceed {MAX_QR_LENGTH} characters.",
                discord.Color.red(),
            )
            return
        if len(stripped.encode("utf-8")) > MAX_QR_UTF8_BYTES:
            await _send_ephemeral_embed(
                interaction,
                "❌ Input exceeds the maximum QR code capacity. Please shorten it.",
                discord.Color.red(),
            )
            return

        await interaction.response.defer(thinking=True)

        try:
            png_bytes = await asyncio.to_thread(_generate_qr_bytes, stripped)
        except DataOverflowError:
            err_embed = discord.Embed(
                description="❌ Input exceeds the maximum QR code capacity. Please shorten it.",
                color=discord.Color.red(),
            )
            try:
                await interaction.edit_original_response(embed=err_embed)
            except (discord.NotFound, discord.HTTPException):
                logger.debug("Failed to update /qr overflow error response")
            return

        with io.BytesIO(png_bytes) as buffer:
            file = discord.File(buffer, filename="qrcode.png")
            await interaction.followup.send(file=file)

    @app_commands.command(name="dm", description="Send a direct message to a user (Admin only)")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        member="The member to send a direct message to",
        message="The message to send (1-2000 characters)",
    )
    async def dm(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        message: app_commands.Range[str, 1, MAX_MESSAGE_LENGTH],
    ) -> None:
        if member.bot:
            await _send_ephemeral_embed(
                interaction,
                "❌ I cannot send direct messages to bot accounts.",
                discord.Color.red(),
            )
            return
        if not message.strip():
            await _send_ephemeral_embed(
                interaction,
                "❌ Message cannot be empty or whitespace only.",
                discord.Color.red(),
            )
            return
        if len(message) > MAX_MESSAGE_LENGTH:
            await _send_ephemeral_embed(
                interaction,
                f"❌ Message cannot exceed {MAX_MESSAGE_LENGTH} characters.",
                discord.Color.red(),
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=True)

        try:
            await member.send(message)
        except discord.Forbidden:
            await _send_ephemeral_embed(
                interaction,
                f"❌ Could not DM {member.mention}. They may have DMs disabled or blocked me.",
                discord.Color.red(),
            )
            return
        except discord.NotFound:
            await _send_ephemeral_embed(
                interaction,
                "❌ That user could not be found.",
                discord.Color.red(),
            )
            return
        except discord.HTTPException as exc:
            logger.warning(
                "Failed to DM user %s via /dm (status=%s, code=%s)",
                member.id,
                exc.status,
                exc.code,
            )
            await _send_ephemeral_embed(
                interaction,
                "⚠️ Failed to send the direct message. Please try again later.",
                discord.Color.red(),
            )
            return

        await _send_ephemeral_embed(
            interaction,
            f"✅ Sent DM to {member.mention}.",
            discord.Color.green(),
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Utils(bot))
