"""Shared helpers for server audit-logging modules."""

from __future__ import annotations

from datetime import datetime, timezone

import discord

_UNSET = object()


def _diff_has_key(diff: object, key: str) -> bool:
    """Return True if ``key`` is explicitly present (not unset/MISSING) on an AuditLogDiff."""
    if diff is None:
        return False

    missing = getattr(getattr(discord, "utils", None), "MISSING", _UNSET)

    try:
        diff_dict = vars(diff)
    except TypeError:
        # Handle objects without __dict__ (e.g. __slots__-based mocks).
        value = getattr(diff, key, _UNSET)
        return value is not _UNSET and value is not missing

    if key in diff_dict:
        return diff_dict[key] is not missing

    # Allow class-level properties (if any) without triggering __getattr__.
    if isinstance(getattr(type(diff), key, None), property):
        try:
            value = getattr(diff, key)
        except AttributeError:
            return False
        return value is not missing

    return False


def _has_change_keys(entry: discord.AuditLogEntry, change_keys: tuple[str, ...]) -> bool:
    """Return True if at least one key in ``change_keys`` is present in before/after diffs."""
    changes = getattr(entry, "changes", None)
    if changes is None:
        return False

    before = getattr(changes, "before", None)
    after = getattr(changes, "after", None)
    return any(
        _diff_has_key(before, key) or _diff_has_key(after, key)
        for key in change_keys
    )


async def get_executor(
    guild: discord.Guild,
    action: discord.AuditLogAction,
    target_id: int | None,
    *,
    max_age_seconds: float = 10.0,
    change_keys: tuple[str, ...] | None = None,
) -> discord.User | discord.Member | None:
    """Look up the recent audit-log executor matching ``action`` and ``target_id``.

    Returns ``None`` if the guild or target ID is missing, the bot lacks
    permissions, the HTTP request fails, or no fresh matching entry is found.
    """
    if guild is None or target_id is None:
        return None

    now = datetime.now(timezone.utc)

    try:
        async for entry in guild.audit_logs(limit=10, action=action):
            created_at = getattr(entry, "created_at", None)
            if created_at is None:
                continue
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)

            age = (now - created_at).total_seconds()
            if age > max_age_seconds:
                # Audit log entries are returned newest-first.
                break

            if entry.target is None or getattr(entry.target, "id", None) != target_id:
                continue

            if change_keys is not None and not _has_change_keys(entry, change_keys):
                continue

            return entry.user
    except (discord.Forbidden, discord.HTTPException):
        return None

    return None


def safe_code(value: object) -> str:
    """Replace backticks so text cannot break Discord inline code spans."""
    return str(value).replace("`", "'")
