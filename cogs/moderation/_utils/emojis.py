"""Lazy, cached application-emoji lookup for moderation embeds and components.

Suggested emoji keys:
    mod_ban, mod_kick, mod_unban, mod_timeout, mod_warn, mod_purge,
    mod_slowmode, mod_lock, mod_unlock, mod_undo, ui_shield, ui_reason,
    ui_dm_ok, ui_dm_fail
"""

import asyncio
import logging

import aiohttp
import discord

logger = logging.getLogger(__name__)

_cache: dict[str, str] | None = None
_lock: asyncio.Lock | None = None


async def get_emojis(bot) -> dict[str, str]:
    global _cache, _lock
    if _cache is not None:
        return _cache

    if _lock is None:
        _lock = asyncio.Lock()

    async with _lock:
        if _cache is not None:
            return _cache

        try:
            emojis = await bot.fetch_application_emojis()
            _cache = {emoji.name: str(emoji) for emoji in emojis}
        except (discord.HTTPException, AttributeError, aiohttp.ClientError, OSError) as exc:
            logger.warning("Failed to fetch application emojis: %s", exc)
            _cache = {}

        return _cache


def e(cache: dict[str, str] | None, name: str, fallback: str = "") -> str:
    if not cache:
        return fallback
    return cache.get(name) or fallback
