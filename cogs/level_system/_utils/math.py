MAX_LEVEL = 1000
MAX_XP = 100_000_000


def xp_for_level(level: int) -> int:
    if level <= 0:
        return 0
    return (
        5 * level * (level - 1) * (2 * level - 1) // 6
        + 25 * level * (level - 1)
        + 100 * level
    )


def level_from_xp(xp: int) -> int:
    if xp <= 0:
        return 0
    low = 0
    high = 1
    while xp_for_level(high) <= xp:
        low = high
        high *= 2
    while low + 1 < high:
        mid = (low + high) // 2
        if xp_for_level(mid) <= xp:
            low = mid
        else:
            high = mid
    return low
