import discord
from datetime import datetime, timezone

from cogs.logs.utils import get_executor, safe_code

_MAX_FIELD_LEN = 1024
_MAX_TOPIC_LEN = 180
_MAX_OVERWRITE_PART_LEN = 220


def _truncate(text: str, limit: int = _MAX_FIELD_LEN) -> str:
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3] + "..."


def _format_items(items: list[str], limit: int = _MAX_OVERWRITE_PART_LEN) -> str:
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


def _overwrite_state(ow):
    if hasattr(ow, "pair") and callable(ow.pair):
        pair = ow.pair()
        if (
            isinstance(pair, tuple)
            and len(pair) == 2
            and hasattr(pair[0], "value")
            and hasattr(pair[1], "value")
        ):
            return (pair[0].value, pair[1].value)
    if isinstance(ow, dict):
        return tuple(sorted((k, v) for k, v in ow.items() if v is not None))
    return ow


def _format_target(target) -> str:
    name = getattr(target, "name", None)
    if name is not None:
        prefix = "@" if isinstance(target, discord.Role) and not name.startswith("@") else ""
        return f"`{safe_code(prefix + name)}`"
    return f"`{safe_code(getattr(target, 'id', target))}`"


async def log_channel_create(channel):
    now = datetime.now(timezone.utc)
    executor = await get_executor(channel.guild, discord.AuditLogAction.channel_create, channel.id)

    embed = discord.Embed(
        title="Channel Created",
        description=f"**Channel:** {channel.mention} (`{safe_code(channel.name)}`)\n**Type:** {str(channel.type).capitalize()}",
        color=0x2ecc71,
        timestamp=now
    )
    if executor:
        embed.add_field(name="Executed by", value=f"{executor.mention} (`{executor.id}`)", inline=False)
    else:
        embed.add_field(name="Executed by", value="Unknown", inline=False)

    embed.add_field(name="Time", value=f"<t:{int(now.timestamp())}:R>", inline=False)
    embed.set_footer(text=f"ID: {channel.id}")
    return embed


async def log_channel_delete(channel):
    now = datetime.now(timezone.utc)
    # For deletion, the channel is gone, but we can check the audit log for the channel ID or name if needed.
    # But usually audit log retains the ID in target.
    executor = await get_executor(channel.guild, discord.AuditLogAction.channel_delete, channel.id)

    embed = discord.Embed(
        title="Channel Deleted",
        description=f"**Channel:** `{safe_code(channel.name)}`\n**Type:** {str(channel.type).capitalize()}",
        color=0xe74c3c,
        timestamp=now
    )
    if executor:
        embed.add_field(name="Executed by", value=f"{executor.mention} (`{executor.id}`)", inline=False)
    else:
        embed.add_field(name="Executed by", value="Unknown", inline=False)

    embed.add_field(name="Time", value=f"<t:{int(now.timestamp())}:R>", inline=False)
    embed.set_footer(text=f"ID: {channel.id}")
    return embed


async def log_channel_update(before, after):
    changes: list[str] = []
    channel_change_keys: list[str] = []
    overwrite_actions: list[discord.AuditLogAction] = []

    if before.name != after.name:
        changes.append(f"**Name:** `{safe_code(before.name)}` -> `{safe_code(after.name)}`")
        channel_change_keys.append("name")

    before_cat_obj = getattr(before, "category", None)
    after_cat_obj = getattr(after, "category", None)
    if before_cat_obj != after_cat_obj:
        before_cat = f"`{safe_code(before_cat_obj.name)}`" if before_cat_obj else "None"
        after_cat = f"`{safe_code(after_cat_obj.name)}`" if after_cat_obj else "None"
        changes.append(f"**Category:** {before_cat} -> {after_cat}")
        channel_change_keys.append("parent_id")

    if hasattr(before, "topic") and hasattr(after, "topic") and (before.topic or None) != (after.topic or None):
        before_topic = f"`{safe_code(_truncate(before.topic, _MAX_TOPIC_LEN))}`" if before.topic else "None"
        after_topic = f"`{safe_code(_truncate(after.topic, _MAX_TOPIC_LEN))}`" if after.topic else "None"
        changes.append(f"**Topic:** {before_topic} -> {after_topic}")
        channel_change_keys.append("topic")

    if hasattr(before, "slowmode_delay") and hasattr(after, "slowmode_delay") and before.slowmode_delay != after.slowmode_delay:
        before_sm = f"`{before.slowmode_delay}s`" if before.slowmode_delay is not None else "None"
        after_sm = f"`{after.slowmode_delay}s`" if after.slowmode_delay is not None else "None"
        changes.append(f"**Slowmode:** {before_sm} -> {after_sm}")
        channel_change_keys.append("slowmode_delay")

    if hasattr(before, "nsfw") and hasattr(after, "nsfw") and before.nsfw != after.nsfw:
        changes.append(f"**NSFW:** `{before.nsfw}` -> `{after.nsfw}`")
        channel_change_keys.append("nsfw")

    if hasattr(before, "bitrate") and hasattr(after, "bitrate") and before.bitrate != after.bitrate:
        changes.append(f"**Bitrate:** `{before.bitrate} bps` -> `{after.bitrate} bps`")
        channel_change_keys.append("bitrate")

    if hasattr(before, "user_limit") and hasattr(after, "user_limit") and before.user_limit != after.user_limit:
        changes.append(f"**User Limit:** `{before.user_limit}` -> `{after.user_limit}`")
        channel_change_keys.append("user_limit")

    before_overwrites = getattr(before, "overwrites", None) or {}
    after_overwrites = getattr(after, "overwrites", None) or {}
    before_map = {getattr(target, "id", target): (target, ow) for target, ow in before_overwrites.items()}
    after_map = {getattr(target, "id", target): (target, ow) for target, ow in after_overwrites.items()}

    ow_added: list[str] = []
    ow_removed: list[str] = []
    ow_modified: list[str] = []
    for target_id in before_map.keys() | after_map.keys():
        in_before = target_id in before_map
        in_after = target_id in after_map
        if in_after and not in_before:
            ow_added.append(_format_target(after_map[target_id][0]))
        elif in_before and not in_after:
            ow_removed.append(_format_target(before_map[target_id][0]))
        else:
            _, b_ow = before_map[target_id]
            a_target, a_ow = after_map[target_id]
            if _overwrite_state(b_ow) != _overwrite_state(a_ow):
                ow_modified.append(_format_target(a_target))

    ow_parts: list[str] = []
    if ow_added:
        ow_added.sort()
        ow_parts.append(f"Added {_format_items(ow_added)}")
        overwrite_actions.append(discord.AuditLogAction.overwrite_create)
    if ow_removed:
        ow_removed.sort()
        ow_parts.append(f"Removed {_format_items(ow_removed)}")
        overwrite_actions.append(discord.AuditLogAction.overwrite_delete)
    if ow_modified:
        ow_modified.sort()
        ow_parts.append(f"Modified {_format_items(ow_modified)}")
        overwrite_actions.append(discord.AuditLogAction.overwrite_update)
    if ow_parts:
        changes.append(f"**Overwrites:** {'; '.join(ow_parts)}")

    if not changes:
        return None

    now = datetime.now(timezone.utc)
    executor = None
    if channel_change_keys:
        executor = await get_executor(
            after.guild,
            discord.AuditLogAction.channel_update,
            after.id,
            change_keys=tuple(channel_change_keys),
        )
    if executor is None and overwrite_actions:
        for action in overwrite_actions:
            executor = await get_executor(after.guild, action, after.id)
            if executor is not None:
                break

    embed = discord.Embed(
        title="Channel Updated",
        description=f"**Channel:** {after.mention} (`{safe_code(after.name)}`)",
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

