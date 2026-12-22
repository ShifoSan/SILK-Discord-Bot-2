import asyncio
import re
import time
from datetime import timedelta

import discord

BAN_CACHE_TTL = 60.0
_MAX_DURATION_SECONDS = 28 * 86400
_UNIT_SECONDS = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}
_DURATION_FULL_RE = re.compile(r"^(?:\d+[smhdw]\s*)+$", re.IGNORECASE | re.ASCII)
_DURATION_PART_RE = re.compile(r"(\d+)([smhdw])", re.IGNORECASE | re.ASCII)

_ban_cache: dict[int, tuple[float, list[tuple[int, str]]]] = {}


async def _send_error(interaction: discord.Interaction, description: str) -> None:
    embed = discord.Embed(description=description, color=discord.Color.red())
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def check_hierarchy(interaction: discord.Interaction, target: discord.abc.User) -> bool:
    """Return True if target may be moderated by the invoker and bot; else send an ephemeral error."""
    guild = interaction.guild
    if guild is None:
        await _send_error(interaction, "⛔ This command can only be used in a server.")
        return False

    if target.id == interaction.user.id:
        await _send_error(interaction, "⛔ You cannot target yourself.")
        return False

    bot_user = guild.me if guild.me is not None else interaction.client.user
    if bot_user is not None and target.id == bot_user.id:
        await _send_error(interaction, "⛔ You cannot target me.")
        return False

    if target.id == guild.owner_id:
        await _send_error(interaction, "⛔ You cannot target the server owner.")
        return False

    if isinstance(target, discord.Member):
        if interaction.user.id != guild.owner_id and interaction.user.top_role <= target.top_role:
            await _send_error(
                interaction,
                "⛔ You cannot punish this user (your highest role must be higher than theirs).",
            )
            return False

        if guild.me is not None and guild.me.top_role <= target.top_role:
            await _send_error(
                interaction,
                "⛔ I cannot punish this user (my highest role must be higher than theirs).",
            )
            return False

    return True


def audit_reason(moderator: discord.abc.User, reason: str | None) -> str:
    return f"[{moderator} ({moderator.id})] {reason or 'No reason provided'}"[:512]


def parse_duration(raw: str) -> timedelta | None:
    text = raw.strip()
    if not text or not _DURATION_FULL_RE.fullmatch(text):
        return None

    total_seconds = 0
    seen_units: set[str] = set()
    for match in _DURATION_PART_RE.finditer(text):
        value = int(match.group(1))
        unit = match.group(2).lower()
        if unit in seen_units or value <= 0:
            return None
        seen_units.add(unit)
        total_seconds += value * _UNIT_SECONDS[unit]
        if total_seconds > _MAX_DURATION_SECONDS:
            return None

    if total_seconds <= 0:
        return None
    return timedelta(seconds=total_seconds)


async def try_dm_user(
    user: discord.abc.User,
    guild_name: str,
    action: str,
    reason: str | None,
    duration: str | None = None,
) -> bool:
    lines = [
        f"**Action:** {action}",
        f"**Server:** {guild_name}",
    ]
    if duration:
        lines.append(f"**Duration:** {duration}")
    lines.append(f"**Reason:** {reason or 'No reason provided'}")

    embed = discord.Embed(
        title=f"{action} Notice",
        description="\n".join(lines),
        color=discord.Color.orange(),
    )
    try:
        await asyncio.wait_for(user.send(embed=embed), timeout=2.0)
        return True
    except (discord.Forbidden, discord.HTTPException, asyncio.TimeoutError):
        return False


async def get_cached_bans(guild: discord.Guild, ttl: float = BAN_CACHE_TTL) -> list[tuple[int, str]]:
    now = time.monotonic()
    cached = _ban_cache.get(guild.id)
    if cached is not None and (now - cached[0]) < ttl:
        return cached[1]

    bans = [(entry.user.id, f"{entry.user} ({entry.user.id})") async for entry in guild.bans(limit=None)]
    _ban_cache[guild.id] = (time.monotonic(), bans)
    return bans


def invalidate_ban_cache(guild_id: int) -> None:
    _ban_cache.pop(guild_id, None)

