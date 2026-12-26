import discord
from datetime import datetime, timezone
from cogs.logs.utils import safe_code


def _format_limited_lines(lines: list[str], limit: int = 1024) -> str:
    """Join lines within Discord's field character limit without breaking lines mid-span."""
    if not lines:
        return ""

    joined = "\n".join(lines)
    if len(joined) <= limit:
        return joined

    selected: list[str] = []
    current_len = 0
    total = len(lines)
    for idx, line in enumerate(lines):
        remaining_after = total - (idx + 1)
        suffix = f"\n... (+{remaining_after} more)" if remaining_after > 0 else ""
        sep_len = 1 if selected else 0
        if current_len + sep_len + len(line) + len(suffix) <= limit:
            selected.append(line)
            current_len += sep_len + len(line)
        else:
            break

    if not selected:
        remaining_after = total - 1
        suffix = f"... (+{remaining_after} more)" if remaining_after > 0 else "..."
        max_first = max(0, limit - len(suffix) - (1 if remaining_after > 0 else 0))
        first = lines[0][:max_first]
        return f"{first}\n{suffix}" if remaining_after > 0 else f"{first}{suffix}"

    omitted = total - len(selected)
    return "\n".join(selected) + f"\n... (+{omitted} more)"


def _format_content(raw_content: str | None) -> str:
    """Return a non-empty, Discord-safe content preview truncated at 1000 chars."""
    content = raw_content or ""
    if not content.strip():
        return "(No Content / Attachment)"
    if len(content) > 1000:
        return content[:1000] + "..."
    return content


def _attachment_key(attachment) -> tuple:
    base_url = (attachment.url or "").split("?", 1)[0]
    return (attachment.id, attachment.filename, base_url)


def _format_attachment(attachment) -> str:
    filename = safe_code(attachment.filename)
    if len(filename) > 200:
        filename = filename[:197] + "..."
    if attachment.url:
        return f"`{filename}` ({attachment.url})"
    return f"`{filename}`"


def _format_sticker(sticker) -> str:
    name = safe_code(sticker.name)
    if len(name) > 200:
        name = name[:197] + "..."
    return f"`{name}`"


def log_message_edit(before, after):
    if before.author.bot:
        return None

    before_raw = before.content or ""
    after_raw = after.content or ""
    content_changed = before_raw != after_raw

    before_attachments = list(getattr(before, "attachments", None) or ())
    after_attachments = list(getattr(after, "attachments", None) or ())
    before_att_keys = {_attachment_key(a) for a in before_attachments}
    after_att_keys = {_attachment_key(a) for a in after_attachments}
    attachments_changed = before_att_keys != after_att_keys

    before_stickers = list(getattr(before, "stickers", None) or ())
    after_stickers = list(getattr(after, "stickers", None) or ())
    before_stk_keys = {(s.id, s.name) for s in before_stickers}
    after_stk_keys = {(s.id, s.name) for s in after_stickers}
    stickers_changed = before_stk_keys != after_stk_keys

    if not content_changed and not attachments_changed and not stickers_changed:
        return None

    now = datetime.now(timezone.utc)
    embed = discord.Embed(
        title="Message Edited",
        description=f"**Author:** {before.author.mention} (`{safe_code(before.author.name)}`)\n**Channel:** {before.channel.mention}",
        color=0xf1c40f,
        timestamp=now
    )

    # Truncate if too long (Discord limit is 1024 for field value)
    before_content = _format_content(before_raw)
    after_content = _format_content(after_raw)

    embed.add_field(name="Before", value=before_content, inline=False)
    embed.add_field(name="After", value=after_content, inline=False)

    if attachments_changed:
        removed_atts = [a for a in before_attachments if _attachment_key(a) not in after_att_keys]
        added_atts = [a for a in after_attachments if _attachment_key(a) not in before_att_keys]
        att_lines = [f"- Removed: {_format_attachment(a)}" for a in removed_atts] + [
            f"- Added: {_format_attachment(a)}" for a in added_atts
        ]
        embed.add_field(name="Attachments", value=_format_limited_lines(att_lines), inline=False)

    if stickers_changed:
        removed_stks = [s for s in before_stickers if (s.id, s.name) not in after_stk_keys]
        added_stks = [s for s in after_stickers if (s.id, s.name) not in before_stk_keys]
        stk_lines = [f"- Removed: {_format_sticker(s)}" for s in removed_stks] + [
            f"- Added: {_format_sticker(s)}" for s in added_stks
        ]
        embed.add_field(name="Stickers", value=_format_limited_lines(stk_lines), inline=False)

    embed.add_field(name="Executed by", value=f"{before.author.mention} (`{before.author.id}`)", inline=False)
    embed.add_field(name="Time", value=f"<t:{int(now.timestamp())}:R>", inline=False)
    embed.set_footer(text=f"ID: {before.id}")
    return embed


def log_message_delete(message):
    if message.author.bot:
        return None

    now = datetime.now(timezone.utc)
    embed = discord.Embed(
        title="Message Deleted",
        description=f"**Author:** {message.author.mention} (`{safe_code(message.author.name)}`)\n**Channel:** {message.channel.mention}",
        color=0xe74c3c,
        timestamp=now
    )

    content = _format_content(message.content)
    embed.add_field(name="Content", value=content, inline=False)

    attachments = list(getattr(message, "attachments", None) or ())
    if attachments:
        att_lines = [f"- {_format_attachment(a)}" for a in attachments]
        embed.add_field(name="Attachments", value=_format_limited_lines(att_lines), inline=False)

    stickers = list(getattr(message, "stickers", None) or ())
    if stickers:
        stk_lines = [f"- {_format_sticker(s)}" for s in stickers]
        embed.add_field(name="Stickers", value=_format_limited_lines(stk_lines), inline=False)

    # A moderator or /purge may have deleted the message; audit logs are not fetched synchronously here.
    embed.add_field(name="Executed by", value="Unknown", inline=False)

    embed.add_field(name="Time", value=f"<t:{int(now.timestamp())}:R>", inline=False)
    embed.set_footer(text=f"ID: {message.id}")
    return embed

