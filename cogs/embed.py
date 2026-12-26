import logging
import re
from typing import TypeAlias
from urllib.parse import urlparse

import discord
from discord.ext import commands

logger = logging.getLogger(__name__)

SendableGuildChannel: TypeAlias = (
    discord.TextChannel
    | discord.VoiceChannel
    | discord.StageChannel
    | discord.Thread
)
SENDABLE_GUILD_CHANNEL_TYPES = (
    discord.TextChannel,
    discord.VoiceChannel,
    discord.StageChannel,
    discord.Thread,
)

DEFAULT_TITLE = "Standard Dynamic Embed Layout"
EMBED_MAX_TITLE = 256
EMBED_MAX_DESCRIPTION = 4096
EMBED_MAX_AUTHOR_NAME = 256
EMBED_MAX_FOOTER_TEXT = 2048
EMBED_MAX_TOTAL = 6000
MAX_URL_LENGTH = 2048
MAX_DISCORD_COLOR = 0xFFFFFF
MAX_SNOWFLAKE_ID = (1 << 64) - 1
MAX_ERROR_VALUE_PREVIEW = 80

VALID_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "description",
        "footer",
        "author name",
        "thumbnail link",
        "embed color",
        "channel",
    }
)
FIELD_ALIASES: dict[str, str] = {
    "footer text": "footer",
}

_FIELD_HEADER_RE = re.compile(r"^[ \t]*#[ \t]+([A-Za-z0-9_ ]+?)[ \t]*$")
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^[ ]{0,3}(`{3,})[ \t]*$")
_COLOR_HEX_RE = re.compile(r"^(?:#|0[xX])?([0-9a-fA-F]{6})$")
_CHANNEL_ID_RE = re.compile(r"(?:<#([0-9]{15,25})>|([0-9]{15,25}))")


def _format_permissions(permissions: list[str]) -> str:
    return ", ".join(perm.replace("_", " ").title() for perm in permissions)


def _preview(value: str, limit: int = MAX_ERROR_VALUE_PREVIEW) -> str:
    """Formats untrusted user input safely for inline code display in errors."""
    cleaned = value.replace("\r", " ").replace("\n", " ").replace("`", "'").strip()
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned


def _parse_hex_color(color_str: str) -> discord.Color | None:
    """Parses a strict 6-digit hex color (#RRGGBB, 0xRRGGBB, 0XRRGGBB, or RRGGBB)."""
    match = _COLOR_HEX_RE.fullmatch(color_str.strip())
    if not match:
        return None
    value = int(match.group(1), 16)
    if not (0 <= value <= MAX_DISCORD_COLOR):
        return None
    return discord.Color(value)


def _validate_http_url(url: str) -> str | None:
    """Validates an http/https URL string and returns an error message if invalid."""
    if not url:
        return "Thumbnail link cannot be empty."
    if len(url) > MAX_URL_LENGTH:
        return f"Thumbnail link exceeds the {MAX_URL_LENGTH}-character limit."
    if url.startswith("[") and "](" in url and url.endswith(")"):
        return (
            "Invalid thumbnail link: use a plain `https://...` URL instead of "
            "Markdown link syntax `[text](url)`."
        )
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return f"Invalid thumbnail link `{_preview(url)}`: URLs cannot contain spaces or control characters."

    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        return f"Invalid thumbnail link `{_preview(url)}`: malformed URL or invalid port number."

    if parsed.scheme.lower() not in {"http", "https"}:
        return f"Invalid thumbnail link `{_preview(url)}`: only `http://` and `https://` URLs are allowed."
    if not parsed.netloc or not hostname:
        return f"Invalid thumbnail link `{_preview(url)}`: missing a valid host name."
    if parsed.username is not None or parsed.password is not None:
        return f"Invalid thumbnail link `{_preview(url)}`: embedded credentials are not allowed."

    return None


def _parse_channel_id(channel_str: str) -> int | None:
    """Parses a channel mention or raw snowflake ID, allowing optional balanced |...| wrappers."""
    cleaned = channel_str.strip()
    if len(cleaned) >= 2 and cleaned.startswith("|") and cleaned.endswith("|"):
        cleaned = cleaned[1:-1].strip()
    match = _CHANNEL_ID_RE.fullmatch(cleaned)
    if not match:
        return None
    channel_id = int(match.group(1) or match.group(2))
    if not (1 <= channel_id <= MAX_SNOWFLAKE_ID):
        return None
    return channel_id


def _missing_channel_perms(
    channel: SendableGuildChannel,
    member: discord.Member,
) -> list[str]:
    """Returns human-readable permissions missing for a member to post embeds in a channel."""
    perms = channel.permissions_for(member)
    missing: list[str] = []
    if not perms.view_channel:
        missing.append("View Channel")
    if isinstance(channel, discord.Thread):
        if not perms.send_messages_in_threads:
            missing.append("Send Messages in Threads")
    else:
        if not perms.send_messages:
            missing.append("Send Messages")
    if not perms.embed_links:
        missing.append("Embed Links")
    return missing


def _validate_embed_limits(
    *,
    title: str,
    description: str | None,
    author_name: str | None,
    footer_text: str | None,
) -> list[str]:
    """Checks individual Discord embed field length limits."""
    errors: list[str] = []
    if len(title) > EMBED_MAX_TITLE:
        errors.append(
            f"Title exceeds Discord's {EMBED_MAX_TITLE}-character limit ({len(title)} chars)."
        )
    if description is not None and len(description) > EMBED_MAX_DESCRIPTION:
        errors.append(
            f"Description exceeds Discord's {EMBED_MAX_DESCRIPTION}-character limit ({len(description)} chars)."
        )
    if author_name is not None and len(author_name) > EMBED_MAX_AUTHOR_NAME:
        errors.append(
            f"Author name exceeds Discord's {EMBED_MAX_AUTHOR_NAME}-character limit ({len(author_name)} chars)."
        )
    if footer_text is not None and len(footer_text) > EMBED_MAX_FOOTER_TEXT:
        errors.append(
            f"Footer text exceeds Discord's {EMBED_MAX_FOOTER_TEXT}-character limit ({len(footer_text)} chars)."
        )
    return errors


class EmbedBuilder(commands.Cog):
    """Builds and dispatches custom Discord embeds from `# <Field>` Markdown blocks."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.valid_fields = VALID_FIELDS

    def parse_embed_content(self, raw_text: str) -> dict[str, str]:
        """Parses `# <field>` blocks, ignoring headers inside fenced code blocks."""
        normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
        parsed_data: dict[str, str] = {}
        current_field: str | None = None
        current_lines: list[str] = []
        active_fence_len: int | None = None

        def _flush_current() -> None:
            if current_field is None:
                return
            field_content = "\n".join(current_lines).strip()
            if field_content:
                parsed_data[current_field] = field_content

        for line in normalized.split("\n"):
            if active_fence_len is not None:
                close_match = _FENCE_CLOSE_RE.match(line)
                if close_match and len(close_match.group(1)) >= active_fence_len:
                    active_fence_len = None
                if current_field is not None:
                    current_lines.append(line)
                continue

            open_match = _FENCE_OPEN_RE.match(line)
            if open_match and "`" not in open_match.group(2):
                active_fence_len = len(open_match.group(1))
                if current_field is not None:
                    current_lines.append(line)
                continue

            header_match = _FIELD_HEADER_RE.match(line)
            if header_match:
                raw_name = re.sub(r"\s+", " ", header_match.group(1)).strip().lower()
                canonical_name = FIELD_ALIASES.get(raw_name, raw_name)
                if canonical_name in self.valid_fields:
                    _flush_current()
                    current_field = canonical_name
                    current_lines = []
                    continue

            if current_field is not None:
                current_lines.append(line)

        _flush_current()
        return parsed_data

    async def _safe_send(
        self,
        destination: discord.abc.Messageable,
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
    ) -> bool:
        """Sends a message safely with mentions suppressed and Discord API errors logged."""
        try:
            await destination.send(
                content=content,
                embed=embed,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            logger.warning(
                "Failed to send message to destination %s: %s",
                getattr(destination, "id", "unknown"),
                exc,
            )
            return False

    async def _resolve_target_channel(
        self,
        ctx: commands.Context,
        channel_str: str | None,
    ) -> tuple[SendableGuildChannel | None, str | None]:
        """Resolves and authorizes the target channel strictly within the invoking guild."""
        guild = ctx.guild
        if guild is None or not isinstance(ctx.author, discord.Member):
            return None, "This command can only be used inside a server."

        bot_member = guild.me
        if bot_member is None:
            return None, "I could not verify my permissions in this server. Please try again."

        target: object = ctx.channel
        if channel_str is not None:
            channel_id = _parse_channel_id(channel_str)
            if channel_id is None:
                return None, (
                    f"Invalid channel `{_preview(channel_str)}`. "
                    "Provide a channel mention (e.g., `<#123456789012345678>`) or numeric channel ID."
                )

            target = self.bot.get_channel(channel_id)
            if target is None:
                try:
                    target = await guild.fetch_channel(channel_id)
                except (discord.NotFound, discord.InvalidData):
                    return None, "I could not find that channel in this server."
                except discord.Forbidden:
                    return None, "I could not find that channel or I do not have permission to view it."
                except discord.HTTPException as exc:
                    logger.warning("Failed to fetch channel %s in guild %s: %s", channel_id, guild.id, exc)
                    return None, "Failed to look up that channel due to a Discord API error."

        target_guild = getattr(target, "guild", None)
        if target_guild is None or target_guild.id != guild.id:
            return None, "I could not find that channel in this server."

        if not isinstance(target, (discord.abc.GuildChannel, discord.Thread)):
            return None, "The specified channel does not support sending embeds."

        author_perms = target.permissions_for(ctx.author)
        if not author_perms.view_channel:
            return None, "I could not find that channel or you do not have access to it."

        if not isinstance(target, SENDABLE_GUILD_CHANNEL_TYPES) or not isinstance(
            target, discord.abc.Messageable
        ):
            return None, "The specified channel does not support sending embeds."

        author_missing = _missing_channel_perms(target, ctx.author)
        if author_missing:
            return None, (
                "You are missing the required permission(s) in that channel: "
                f"**{_format_permissions(author_missing)}**."
            )

        bot_missing = _missing_channel_perms(target, bot_member)
        if bot_missing:
            return None, (
                "I am missing the required permission(s) in that channel: "
                f"**{_format_permissions(bot_missing)}**."
            )

        if isinstance(target, discord.Thread):
            if target.archived:
                return None, "That thread is archived. Please unarchive it before sending an embed there."
            if target.locked:
                if not author_perms.manage_threads:
                    return None, "That thread is locked and you lack **Manage Threads** permission."
                if not target.permissions_for(bot_member).manage_threads:
                    return None, "That thread is locked and I lack **Manage Threads** permission."

        return target, None

    async def cog_command_error(
        self,
        ctx: commands.Context,
        error: commands.CommandError,
    ) -> None:
        """Handles check failures and unexpected errors raised by commands in this cog."""
        if ctx.command is not None and ctx.command.has_error_handler():
            return

        err: BaseException = (
            error.original if isinstance(error, commands.CommandInvokeError) else error
        )
        cmd_name = ctx.command.qualified_name if ctx.command else "unknown"

        if isinstance(err, commands.NoPrivateMessage):
            description = "⛔ This command can only be used inside a server."
        elif isinstance(err, commands.MissingPermissions):
            perms = _format_permissions(err.missing_permissions)
            description = f"⛔ You are missing the required permission(s): **{perms}**."
        elif isinstance(err, commands.BotMissingPermissions):
            perms = _format_permissions(err.missing_permissions)
            description = f"⛔ I am missing the required permission(s): **{perms}**."
        elif isinstance(err, commands.CommandOnCooldown):
            description = (
                f"⏳ This command is on cooldown. Try again in **{err.retry_after:.1f}s**."
            )
        else:
            logger.exception(
                "Unhandled error in embed command '%s'",
                cmd_name,
                exc_info=(type(err), err, err.__traceback__),
            )
            description = "⚠️ Something went wrong while running this command. Please try again later."

        await self._safe_send(ctx.channel, content=description)

    @commands.command(name="embed")
    @commands.guild_only()
    @commands.has_permissions(embed_links=True)
    async def embed(self, ctx: commands.Context, *, raw_message: str = "") -> None:
        """Creates a customized embed based on `# <Field>` Markdown blocks."""
        prefix = ctx.clean_prefix or "!"
        data = self.parse_embed_content(raw_message)

        if not data:
            await self._safe_send(
                ctx.channel,
                content=(
                    f"❌ No valid embed fields found. Run `{prefix}embed_format` "
                    "to see the required `# <Field>` syntax."
                ),
            )
            return

        validation_errors: list[str] = []

        # Fallbacks & Defaults
        title = data.get("title", DEFAULT_TITLE)
        description = data.get("description")
        author_name = data.get("author name")
        thumbnail_url = data.get("thumbnail link")
        footer_text = data.get("footer")

        # Validate Color
        embed_color = discord.Color.blue()
        color_str = data.get("embed color")
        if color_str is not None:
            parsed_color = _parse_hex_color(color_str)
            if parsed_color is None:
                validation_errors.append(
                    f"Invalid embed color `{_preview(color_str)}`. "
                    "Use a 6-digit hex color like `#FF0000` or `0xFF0000`."
                )
            else:
                embed_color = parsed_color

        # Validate Thumbnail URL
        url_error: str | None = None
        if thumbnail_url is not None:
            url_error = _validate_http_url(thumbnail_url)
            if url_error is not None:
                validation_errors.append(url_error)

        # Validate Individual Field Limits
        validation_errors.extend(
            _validate_embed_limits(
                title=title,
                description=description,
                author_name=author_name,
                footer_text=footer_text,
            )
        )

        # Build Embed (even before checking total length)
        embed = discord.Embed(
            title=title,
            description=description,
            color=embed_color,
        )
        if author_name is not None:
            embed.set_author(name=author_name)
        if thumbnail_url is not None and url_error is None:
            embed.set_thumbnail(url=thumbnail_url)
        if footer_text is not None:
            embed.set_footer(text=footer_text)

        total_length = len(embed)
        if total_length > EMBED_MAX_TOTAL:
            validation_errors.append(
                f"Total embed content exceeds Discord's {EMBED_MAX_TOTAL}-character limit ({total_length} chars)."
            )

        # Validate & Authorize Target Channel
        target_channel, channel_error = await self._resolve_target_channel(
            ctx,
            data.get("channel"),
        )
        if channel_error is not None:
            validation_errors.append(channel_error)

        if validation_errors or target_channel is None:
            error_lines = "\n".join(f"- {err}" for err in validation_errors)
            await self._safe_send(
                ctx.channel,
                content=f"❌ Could not send embed:\n{error_lines}",
            )
            return

        try:
            await target_channel.send(
                embed=embed,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            await self._safe_send(
                ctx.channel,
                content="❌ I do not have permission to send embeds or view that destination channel.",
            )
            return
        except discord.NotFound:
            await self._safe_send(
                ctx.channel,
                content="❌ That destination channel no longer exists.",
            )
            return
        except discord.HTTPException as exc:
            logger.warning(
                "HTTPException while sending embed to channel %s (guild %s): %s",
                target_channel.id,
                ctx.guild.id if ctx.guild else "none",
                exc,
            )
            await self._safe_send(
                ctx.channel,
                content="❌ Discord rejected the embed request. Please check your URL, fields, and try again.",
            )
            return

        if target_channel.id != ctx.channel.id:
            await self._safe_send(
                ctx.channel,
                content=f"✅ Embed has been dispatched successfully to {target_channel.mention}!",
            )

    @commands.command(name="embed_format")
    async def embed_format(self, ctx: commands.Context) -> None:
        """Displays manual formatting parameters for the !embed operation."""
        prefix = ctx.clean_prefix or "!"
        format_guide = (
            "💡 **S.I.L.K. Embed Builder Manual**\n"
            f"Write your configuration lines directly after `{prefix}embed`. "
            "Field names are case-insensitive and can appear in any order.\n\n"
            "⚠️ **Rule:** Every parameter header must begin with `# <Field Name>` "
            "(the space after `#` is required). `# <Field>` lines inside fenced code blocks "
            "(```` ``` ````) are ignored. Blank field values are ignored.\n\n"
            "📋 **Copy & Paste Blueprint Template:**\n"
            "```text\n"
            f"{prefix}embed\n"
            "# Title\n"
            "Your Awesome Title Here\n\n"
            "# Description\n"
            "This is the core content message. You can write paragraphs here!\n\n"
            "# Embed Color\n"
            "0xFF0000\n\n"
            "# Author Name\n"
            "S.I.L.K. Bot Engine\n\n"
            "# Thumbnail Link\n"
            "https://example.com/image.png\n\n"
            "# Footer Text\n"
            "End notes display here\n\n"
            "# Channel\n"
            "<#CHANNEL_ID>\n"
            "```\n"
            "*Notes:*\n"
            "- Colors accept 6-digit hex values (`#FF0000`, `0xFF0000`, or `FF0000`).\n"
            "- Thumbnail links must be plain `http://` or `https://` URLs (not Markdown `[text](url)`).\n"
            "- Omit `# Channel` to post in the current channel. You and the bot must both have "
            "`View Channel`, `Send Messages` (`Send Messages in Threads` for threads), and "
            "`Embed Links` in the destination channel — invalid or unauthorized channels return an error."
        )
        await self._safe_send(ctx.channel, content=format_guide)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(EmbedBuilder(bot))
