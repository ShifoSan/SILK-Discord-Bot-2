"""Lazy, cached application-emoji lookup for moderation embeds and components.

Suggested emoji keys:
    mod_ban, mod_kick, mod_unban, mod_timeout, mod_warn, mod_purge,
    mod_slowmode, mod_lock, mod_unlock, mod_undo, ui_shield, ui_reason,
    ui_dm_ok, ui_dm_fail
"""

import asyncio
import logging
import time

import aiohttp
import discord

logger = logging.getLogger(__name__)

_FAILURE_COOLDOWN = 60.0
_cache: dict[str, str] | None = None
_retry_after: float = 0.0
_lock: asyncio.Lock | None = None


async def get_emojis(bot) -> dict[str, str]:
    global _cache, _retry_after, _lock
    if _cache is not None:
        return _cache
    if time.monotonic() < _retry_after:
        return {}

    if _lock is None:
        _lock = asyncio.Lock()

    async with _lock:
        if _cache is not None:
            return _cache
        if time.monotonic() < _retry_after:
            return {}

        try:
            emojis = await bot.fetch_application_emojis()
            _cache = {emoji.name: str(emoji) for emoji in emojis}
            _retry_after = 0.0
            return _cache
        except (discord.HTTPException, discord.ClientException, AttributeError, aiohttp.ClientError, OSError) as exc:
            logger.warning("Failed to fetch application emojis: %s", exc)
            _retry_after = time.monotonic() + _FAILURE_COOLDOWN
            return {}


def e(cache: dict[str, str] | None, name: str, fallback: str = "") -> str:
    if not cache:
        return fallback
    return cache.get(name) or fallback
