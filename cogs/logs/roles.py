import discord
from datetime import datetime, timezone

from cogs.logs.utils import get_executor, safe_code

_MAX_FIELD_LEN = 1024
_MAX_PERM_PART_LEN = 380


def _truncate(text: str, limit: int = _MAX_FIELD_LEN) -> str:
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3] + "..."


def _format_items(items: list[str], limit: int = _MAX_PERM_PART_LEN) -> str:
    if not items:
        return "None"
    shown: list[str] = []
    current_len = 0
    total = len(items)
    for idx, item in enumerate(items):
        addition = item if not shown else f", {item}"
        remaining_after = total - (idx + 1)
        reserve = len(f" (+{remaining_after} more)") if remaining_after > 0 else 0
        if shown and current_len + len(addition) + reserve > limit:
            return ", ".join(shown) + f" (+{total - idx} more)"
        if not shown and len(item) + reserve > limit:
            if remaining_after > 0:
                return f"{_truncate(item, max(3, limit - reserve))} (+{remaining_after} more)"
            return _truncate(item, limit)
        shown.append(item)
        current_len += len(addition)
    return ", ".join(shown)


async def log_role_create(role):
    now = datetime.now(timezone.utc)
    executor = await get_executor(role.guild, discord.AuditLogAction.role_create, role.id)
    embed = discord.Embed(
        title="Role Created",
        description=f"**Role:** {role.mention} (`{safe_code(role.name)}`)",
        color=0x2ecc71,
        timestamp=now
    )
    if executor:
        embed.add_field(name="Executed by", value=f"{executor.mention} (`{executor.id}`)", inline=False)
    else:
        embed.add_field(name="Executed by", value="Unknown", inline=False)

    embed.add_field(name="Time", value=f"<t:{int(now.timestamp())}:R>", inline=False)
    embed.set_footer(text=f"ID: {role.id}")
    return embed


async def log_role_delete(role):
    now = datetime.now(timezone.utc)
    executor = await get_executor(role.guild, discord.AuditLogAction.role_delete, role.id)
    embed = discord.Embed(
        title="Role Deleted",
        description=f"**Role:** `{safe_code(role.name)}`",
        color=0xe74c3c,
        timestamp=now
    )
    if executor:
        embed.add_field(name="Executed by", value=f"{executor.mention} (`{executor.id}`)", inline=False)
    else:
        embed.add_field(name="Executed by", value="Unknown", inline=False)

    embed.add_field(name="Time", value=f"<t:{int(now.timestamp())}:R>", inline=False)
    embed.set_footer(text=f"ID: {role.id}")
    return embed


async def log_role_update(before, after):
    changes: list[str] = []
    change_keys: list[str] = []

    if before.name != after.name:
        changes.append(f"**Name:** `{safe_code(before.name)}` -> `{safe_code(after.name)}`")
        change_keys.append("name")

    if before.color != after.color:
        changes.append(f"**Color:** `{before.color}` -> `{after.color}`")
        change_keys.extend(("color", "colour"))

    if before.permissions.value != after.permissions.value:
        try:
            before_perms = dict(before.permissions)
            after_perms = dict(after.permissions)
            added = sorted(
                name.replace("_", " ").title()
                for name, enabled in after_perms.items()
                if enabled and not before_perms.get(name, False)
            )
            removed = sorted(
                name.replace("_", " ").title()
                for name, enabled in before_perms.items()
                if enabled and not after_perms.get(name, False)
            )
            perm_parts: list[str] = []
            if added:
                perm_parts.append(f"Added: {_format_items(added)}")
            if removed:
                perm_parts.append(f"Removed: {_format_items(removed)}")
            if perm_parts:
                changes.append(f"**Permissions:** {'; '.join(perm_parts)}")
            else:
                changes.append("**Permissions:** Changed")
        except TypeError:
            changes.append("**Permissions:** Changed")
        change_keys.append("permissions")

    if before.hoist != after.hoist:
        changes.append(f"**Hoisted:** `{before.hoist}` -> `{after.hoist}`")
        change_keys.append("hoist")

    if before.mentionable != after.mentionable:
        changes.append(f"**Mentionable:** `{before.mentionable}` -> `{after.mentionable}`")
        change_keys.append("mentionable")

    before_icon = getattr(before, "icon", None)
    after_icon = getattr(after, "icon", None)
    if before_icon != after_icon:
        if before_icon is None and after_icon is not None:
            changes.append("**Icon:** Added")
        elif before_icon is not None and after_icon is None:
            changes.append("**Icon:** Removed")
        else:
            changes.append("**Icon:** Updated")
        change_keys.append("icon")

    before_emoji_val = getattr(before, "unicode_emoji", None)
    after_emoji_val = getattr(after, "unicode_emoji", None)
    if (before_emoji_val or None) != (after_emoji_val or None):
        before_emoji = f"`{safe_code(before_emoji_val)}`" if before_emoji_val else "None"
        after_emoji = f"`{safe_code(after_emoji_val)}`" if after_emoji_val else "None"
        changes.append(f"**Unicode Emoji:** {before_emoji} -> {after_emoji}")
        change_keys.append("unicode_emoji")

    if not changes:
        return None

    now = datetime.now(timezone.utc)
    executor = await get_executor(
        after.guild,
        discord.AuditLogAction.role_update,
        after.id,
        change_keys=tuple(change_keys),
    )
    embed = discord.Embed(
        title="Role Updated",
        description=f"**Role:** {after.mention} (`{safe_code(after.name)}`)",
        color=0xf1c40f,
        timestamp=now
    )
    embed.add_field(name="Changes", value=_truncate("\n".join(changes), _MAX_FIELD_LEN), inline=False)

    if executor:
        embed.add_field(name="Executed by", value=f"{executor.mention} (`{executor.id}`)", inline=False)
    else:
        embed.add_field(name="Executed by", value="Unknown", inline=False)

    embed.add_field(name="Time", value=f"<t:{int(now.timestamp())}:R>", inline=False)
    embed.set_footer(text=f"ID: {after.id}")
    return embed

