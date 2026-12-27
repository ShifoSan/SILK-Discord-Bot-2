MAX_LEVEL = 1000
MAX_XP = 100_000_000

# Note on MAX_XP vs MAX_LEVEL:
# With step cost 5*k^2 + 50*k + 100 per level, xp_for_level(386) = 99,235,775,
# xp_for_level(387) = 100,000,155 (> MAX_XP), and xp_for_level(1000) = 1,689,242,500.
# MAX_XP caps organic XP grants in database.grant_xp_atomic(), while level_from_xp()
# clamps the resulting level to [0, MAX_LEVEL] without clamping XP to MAX_XP so that
# level_from_xp(xp_for_level(L)) == L holds for every 0 <= L <= MAX_LEVEL (e.g. admin set_level).


def xp_for_level(level: int) -> int:
    """Return total cumulative XP required to reach ``level``.

    Uses the O(1) closed-form sum of ``5*k^2 + 50*k + 100`` for ``0 <= k < level``.
    Levels <= 0 return 0; levels > ``MAX_LEVEL`` are clamped to ``MAX_LEVEL``.
    """
    if level <= 0:
        return 0
    if level > MAX_LEVEL:
        level = MAX_LEVEL
    return (
        5 * level * (level - 1) * (2 * level - 1) // 6
        + 25 * level * (level - 1)
        + 100 * level
    )


def level_from_xp(xp: int) -> int:
    """Return the highest level in ``[0, MAX_LEVEL]`` reachable with ``xp``.

    Negative XP is clamped to 0, and XP at or above ``xp_for_level(MAX_LEVEL)``
    returns ``MAX_LEVEL`` via O(log MAX_LEVEL) exact integer binary search.
    """
    if xp <= 0:
        return 0
    if xp >= xp_for_level(MAX_LEVEL):
        return MAX_LEVEL
    low = 0
    high = MAX_LEVEL
    while low + 1 < high:
        mid = (low + high) // 2
        if xp_for_level(mid) <= xp:
            low = mid
        else:
            high = mid
    return low

