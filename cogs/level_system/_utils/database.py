import asyncio
import copy
import logging
import time
import weakref
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from cogs.level_system._utils.math import MAX_LEVEL, MAX_XP

DB_NAME = "silk_level_system"
USERS_COLLECTION = "users"
CONFIGS_COLLECTION = "guild_configs"
DB_TIMEOUT = 3.0
CONFIG_CACHE_TTL = 60.0
CONFIG_CACHE_MAX_SIZE = 256

DEFAULT_CONFIG: dict = {
    "text_min_xp": 15,
    "text_max_xp": 25,
    "text_cooldown": 60,
    "reaction_cooldown": 60,
    "vc_xp_per_minute": 5,
    "vc_xp_enabled": True,
    "spam_channels_blacklist": [],
    "spam_min_length": 5,
    "role_rewards": {},
    "level_up_channel": None,
    "level_up_thread_id": None,
}

DEFAULT_USER_FIELDS: dict = {
    "xp": 0,
    "level": 0,
    "vc_xp": 0,
    "in_server": True,
    "last_text_xp": None,
    "last_reaction_xp": None,
    "last_vc_join": None,
}

logger = logging.getLogger(__name__)

_client_refs: dict[int, weakref.ref | None] = {}
_indexes_ready_clients: set[int] = set()
_index_locks: dict[tuple[int, int], asyncio.Lock] = {}
_config_cache: OrderedDict[tuple[int, int], tuple[float, dict]] = OrderedDict()
_config_cache_version = 0


def _purge_client(client_id: int) -> None:
    _client_refs.pop(client_id, None)
    _indexes_ready_clients.discard(client_id)
    for key in [k for k in _index_locks if k[1] == client_id]:
        _index_locks.pop(key, None)
    for key in [k for k in _config_cache if k[0] == client_id]:
        _config_cache.pop(key, None)


def _track_client(client) -> int:
    client_id = id(client)
    existing = _client_refs.get(client_id)
    if existing is not None:
        if existing() is client:
            return client_id
        _purge_client(client_id)
    elif client_id in _client_refs:
        return client_id

    try:
        def _on_gc(dead_ref, cid=client_id) -> None:
            if _client_refs.get(cid) is dead_ref:
                _purge_client(cid)

        _client_refs[client_id] = weakref.ref(client, _on_gc)
    except TypeError:
        _client_refs[client_id] = None
    return client_id


def invalidate_guild_config_cache(guild_id: int | None = None, *, bot=None) -> None:
    """Invalidate cached guild configs (all, per-bot, or per-guild)."""
    global _config_cache_version
    _config_cache_version += 1
    if bot is not None:
        client = getattr(bot, "mongo_client", None)
        if client is None:
            return
        client_id = id(client)
        if guild_id is None:
            for key in [k for k in _config_cache if k[0] == client_id]:
                _config_cache.pop(key, None)
        else:
            _config_cache.pop((client_id, guild_id), None)
        return

    if guild_id is None:
        _config_cache.clear()
    else:
        for key in [k for k in _config_cache if k[1] == guild_id]:
            _config_cache.pop(key, None)


def _get_cached_config(client_id: int, guild_id: int) -> dict | None:
    key = (client_id, guild_id)
    entry = _config_cache.get(key)
    if entry is None:
        return None
    expires_at, config = entry
    if time.monotonic() >= expires_at:
        _config_cache.pop(key, None)
        return None
    _config_cache.move_to_end(key)
    return copy.deepcopy(config)


def _set_cached_config(client_id: int, guild_id: int, config: dict) -> None:
    key = (client_id, guild_id)
    now = time.monotonic()
    if key not in _config_cache and len(_config_cache) >= CONFIG_CACHE_MAX_SIZE:
        expired = [k for k, (exp, _) in _config_cache.items() if now >= exp]
        for exp_key in expired:
            _config_cache.pop(exp_key, None)
        while len(_config_cache) >= CONFIG_CACHE_MAX_SIZE:
            _config_cache.popitem(last=False)
    _config_cache[key] = (now + CONFIG_CACHE_TTL, copy.deepcopy(config))
    _config_cache.move_to_end(key)


def _copy_default_config(guild_id: int) -> dict:
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["guild_id"] = guild_id
    return config


def _copy_default_user(guild_id: int, user_id: int) -> dict:
    return {"guild_id": guild_id, "user_id": user_id, **DEFAULT_USER_FIELDS}


def _excluded_top_keys(*mappings: dict | None) -> set[str]:
    excluded: set[str] = set()
    for mapping in mappings:
        if not mapping:
            continue
        for key in mapping:
            excluded.add(key)
            if "." in key:
                excluded.add(key.split(".", 1)[0])
    return excluded


def _to_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _pipeline_capped_inc_expr(field: str, gain: int) -> dict:
    """Atomically increment ``field`` up to ``MAX_XP`` without shrinking values >= ``MAX_XP``."""
    field_val = {"$ifNull": [f"${field}", 0]}
    return {
        "$cond": {
            "if": {"$gte": [field_val, MAX_XP]},
            "then": field_val,
            "else": {"$min": [{"$add": [field_val, gain]}, MAX_XP]},
        }
    }


def _pipeline_literal(value):
    if isinstance(value, (dict, list)) or (isinstance(value, str) and value.startswith("$")):
        return {"$literal": value}
    return value


def is_db_available(bot) -> bool:
    return getattr(bot, "mongo_client", None) is not None


def _get_db(bot):
    client = getattr(bot, "mongo_client", None)
    if client is None:
        return None
    return client[DB_NAME]


async def ensure_indexes(bot) -> bool:
    client = getattr(bot, "mongo_client", None)
    if client is None:
        return False
    client_id = _track_client(client)
    if client_id in _indexes_ready_clients:
        return True

    loop_id = id(asyncio.get_running_loop())
    lock_key = (loop_id, client_id)
    lock = _index_locks.get(lock_key)
    if lock is None:
        lock = asyncio.Lock()
        _index_locks[lock_key] = lock

    async with lock:
        current_client = getattr(bot, "mongo_client", None)
        if current_client is None:
            return False
        if current_client is not client:
            return await ensure_indexes(bot)
        if client_id in _indexes_ready_clients:
            return True
        db = current_client[DB_NAME]
        try:
            async def _create() -> None:
                configs = db[CONFIGS_COLLECTION]
                users = db[USERS_COLLECTION]
                await configs.create_index([("guild_id", 1)], unique=True)
                await users.create_index([("guild_id", 1), ("user_id", 1)], unique=True)
                # Compound indexes match (guild_id, in_server=True) + sort (score DESC, user_id ASC)
                # and tie-break rank counts without blocking sorts.
                await users.create_index([("guild_id", 1), ("in_server", 1), ("xp", -1), ("user_id", 1)])
                await users.create_index([("guild_id", 1), ("in_server", 1), ("vc_xp", -1), ("user_id", 1)])

            await asyncio.wait_for(_create(), timeout=DB_TIMEOUT)
            _indexes_ready_clients.add(client_id)
            for key in [k for k in _index_locks if k[1] == client_id]:
                _index_locks.pop(key, None)
            return True
        except (PyMongoError, asyncio.TimeoutError) as exc:
            logger.warning("Failed to create level system indexes: %s", exc)
            return False


async def get_guild_config(bot, guild_id: int) -> dict:
    client = getattr(bot, "mongo_client", None)
    if client is None:
        return _copy_default_config(guild_id)
    client_id = _track_client(client)
    cached = _get_cached_config(client_id, guild_id)
    if cached is not None:
        return cached

    cache_version = _config_cache_version
    if not await ensure_indexes(bot):
        return _copy_default_config(guild_id)
    db = _get_db(bot)
    if db is None:
        return _copy_default_config(guild_id)
    try:
        async def _fetch() -> dict | None:
            configs = db[CONFIGS_COLLECTION]
            doc = await configs.find_one({"guild_id": guild_id})
            if doc is not None:
                return doc
            try:
                return await configs.find_one_and_update(
                    {"guild_id": guild_id},
                    {"$setOnInsert": _copy_default_config(guild_id)},
                    upsert=True,
                    return_document=ReturnDocument.AFTER,
                )
            except DuplicateKeyError:
                return await configs.find_one({"guild_id": guild_id})

        doc = await asyncio.wait_for(_fetch(), timeout=DB_TIMEOUT)
        defaults = _copy_default_config(guild_id)
        config = {**defaults, **(doc or {})}
        if (
            doc is not None
            and _config_cache_version == cache_version
            and getattr(bot, "mongo_client", None) is client
        ):
            _set_cached_config(client_id, guild_id, config)
        return copy.deepcopy(config)
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to fetch guild config for guild=%s: %s", guild_id, exc)
        return _copy_default_config(guild_id)


async def update_guild_config(bot, guild_id: int, updates: dict) -> bool:
    if not await ensure_indexes(bot):
        return False
    db = _get_db(bot)
    if db is None:
        return False
    excluded = _excluded_top_keys(updates) | {"guild_id"}
    set_on_insert = {
        k: v for k, v in _copy_default_config(guild_id).items() if k not in excluded
    }
    update_doc: dict = {}
    if updates:
        update_doc["$set"] = updates
    if set_on_insert:
        update_doc["$setOnInsert"] = set_on_insert
    if not update_doc:
        return True
    invalidate_guild_config_cache(guild_id, bot=bot)
    try:
        await asyncio.wait_for(
            db[CONFIGS_COLLECTION].update_one(
                {"guild_id": guild_id},
                update_doc,
                upsert=True,
            ),
            timeout=DB_TIMEOUT,
        )
        return True
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to update guild config for guild=%s: %s", guild_id, exc)
        return False
    finally:
        invalidate_guild_config_cache(guild_id, bot=bot)


async def get_user_data(bot, guild_id: int, user_id: int) -> dict:
    defaults = _copy_default_user(guild_id, user_id)
    if not await ensure_indexes(bot):
        return defaults
    db = _get_db(bot)
    if db is None:
        return defaults
    try:
        doc = await asyncio.wait_for(
            db[USERS_COLLECTION].find_one({"guild_id": guild_id, "user_id": user_id}),
            timeout=DB_TIMEOUT,
        )
        return {**defaults, **(doc or {})}
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to fetch user data for guild=%s user=%s: %s", guild_id, user_id, exc)
        return defaults


async def save_user_data(
    bot,
    guild_id: int,
    user_id: int,
    updates: dict | None = None,
    *,
    inc: dict | None = None,
) -> bool:
    if not await ensure_indexes(bot):
        return False
    db = _get_db(bot)
    if db is None:
        return False
    excluded = _excluded_top_keys(updates, inc)
    set_on_insert = {
        k: v for k, v in DEFAULT_USER_FIELDS.items() if k not in excluded
    }
    update_doc: dict = {}
    if updates:
        update_doc["$set"] = updates
    if inc:
        update_doc["$inc"] = inc
    if set_on_insert:
        update_doc["$setOnInsert"] = set_on_insert
    if not update_doc:
        return True
    try:
        await asyncio.wait_for(
            db[USERS_COLLECTION].update_one(
                {"guild_id": guild_id, "user_id": user_id},
                update_doc,
                upsert=True,
            ),
            timeout=DB_TIMEOUT,
        )
        return True
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to save user data for guild=%s user=%s: %s", guild_id, user_id, exc)
        return False


async def grant_xp_atomic(
    bot,
    guild_id: int,
    user_id: int,
    xp_gain: int,
    *,
    vc_xp_gain: int = 0,
    cooldown_field: str | None = None,
    cooldown_seconds: float = 0,
    now: datetime | None = None,
    extra_set: dict | None = None,
) -> dict | None:
    if not await ensure_indexes(bot):
        return None
    db = _get_db(bot)
    if db is None:
        return None
    now_utc = _to_utc(now)
    safe_xp_gain = min(max(0, xp_gain), MAX_XP)
    safe_vc_xp_gain = min(max(0, vc_xp_gain), MAX_XP)

    base_filter = {"guild_id": guild_id, "user_id": user_id}
    query: dict = dict(base_filter)
    if cooldown_field and cooldown_seconds > 0:
        cutoff = now_utc - timedelta(seconds=cooldown_seconds)
        query["$or"] = [
            {cooldown_field: None},
            {cooldown_field: {"$exists": False}},
            {cooldown_field: {"$lte": cutoff}},
        ]

    # Aggregation-pipeline update caps organic xp/vc_xp atomically at MAX_XP while
    # leaving values >= MAX_XP (e.g. admin set_level) intact and always applying extra_set.
    set_stage: dict = {"in_server": True}
    if extra_set:
        for key, value in extra_set.items():
            set_stage[key] = _pipeline_literal(value)
    if cooldown_field:
        set_stage[cooldown_field] = now_utc
    if safe_xp_gain > 0:
        set_stage["xp"] = _pipeline_capped_inc_expr("xp", safe_xp_gain)
    if safe_vc_xp_gain > 0:
        set_stage["vc_xp"] = _pipeline_capped_inc_expr("vc_xp", safe_vc_xp_gain)

    update_pipeline = [{"$set": set_stage}]

    try:
        async def _grant() -> dict | None:
            users = db[USERS_COLLECTION]
            try:
                await users.update_one(
                    base_filter,
                    {"$setOnInsert": dict(DEFAULT_USER_FIELDS)},
                    upsert=True,
                )
            except DuplicateKeyError:
                pass
            try:
                return await users.find_one_and_update(
                    query,
                    update_pipeline,
                    upsert=False,
                    return_document=ReturnDocument.AFTER,
                )
            except DuplicateKeyError:
                return None

        return await asyncio.wait_for(_grant(), timeout=DB_TIMEOUT)
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to grant XP for guild=%s user=%s: %s", guild_id, user_id, exc)
        return None


async def claim_level_up(bot, guild_id: int, user_id: int, new_level: int) -> dict | None:
    target_level = min(new_level, MAX_LEVEL)
    if target_level <= 0:
        return None
    if not await ensure_indexes(bot):
        return None
    db = _get_db(bot)
    if db is None:
        return None
    try:
        return await asyncio.wait_for(
            db[USERS_COLLECTION].find_one_and_update(
                {
                    "guild_id": guild_id,
                    "user_id": user_id,
                    "$or": [
                        {"level": {"$lt": target_level}},
                        {"level": None},
                        {"level": {"$exists": False}},
                    ],
                },
                {"$set": {"level": target_level}},
                return_document=ReturnDocument.AFTER,
            ),
            timeout=DB_TIMEOUT,
        )
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning(
            "Failed to claim level-up for guild=%s user=%s level=%s: %s",
            guild_id,
            user_id,
            target_level,
            exc,
        )
        return None


async def set_member_in_server(bot, guild_id: int, user_id: int, in_server: bool) -> bool:
    if not await ensure_indexes(bot):
        return False
    db = _get_db(bot)
    if db is None:
        return False
    updates: dict = {"in_server": in_server}
    if not in_server:
        updates["last_vc_join"] = None
    try:
        await asyncio.wait_for(
            db[USERS_COLLECTION].update_one(
                {"guild_id": guild_id, "user_id": user_id},
                {"$set": updates},
                upsert=False,
            ),
            timeout=DB_TIMEOUT,
        )
        return True
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning(
            "Failed to update member presence for guild=%s user=%s: %s",
            guild_id,
            user_id,
            exc,
        )
        return False


async def get_top_users(
    bot,
    guild_id: int,
    limit: int = 10,
    skip: int = 0,
    sort_by_vc: bool = False,
) -> list[dict] | None:
    if not await ensure_indexes(bot):
        return None
    db = _get_db(bot)
    if db is None:
        return None
    if limit <= 0:
        return []
    safe_skip = max(0, skip)
    sort_field = "vc_xp" if sort_by_vc else "xp"
    try:
        cursor = (
            db[USERS_COLLECTION]
            .find({"guild_id": guild_id, "in_server": True})
            .sort([(sort_field, -1), ("user_id", 1)])
            .skip(safe_skip)
            .limit(limit)
        )
        return await asyncio.wait_for(cursor.to_list(length=limit), timeout=DB_TIMEOUT)
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to fetch top users for guild=%s: %s", guild_id, exc)
        return None


async def get_user_rank(
    bot,
    guild_id: int,
    user_id: int,
    sort_by_vc: bool = False,
    score: int | None = None,
) -> int | None:
    if not await ensure_indexes(bot):
        return None
    db = _get_db(bot)
    if db is None:
        return None
    sort_field = "vc_xp" if sort_by_vc else "xp"
    try:
        async def _rank() -> int:
            resolved_score = score
            if resolved_score is None:
                doc = await db[USERS_COLLECTION].find_one(
                    {"guild_id": guild_id, "user_id": user_id}
                )
                user = {**_copy_default_user(guild_id, user_id), **(doc or {})}
                raw_score = user.get(sort_field)
                resolved_score = 0 if raw_score is None else raw_score
            # Match get_top_users() filter (in_server: True) and tie-break order
            # (score DESC, user_id ASC).
            count = await db[USERS_COLLECTION].count_documents(
                {
                    "guild_id": guild_id,
                    "in_server": True,
                    "$or": [
                        {sort_field: {"$gt": resolved_score}},
                        {sort_field: resolved_score, "user_id": {"$lt": user_id}},
                    ],
                }
            )
            return count + 1

        return await asyncio.wait_for(_rank(), timeout=DB_TIMEOUT)
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to compute rank for guild=%s user=%s: %s", guild_id, user_id, exc)
        return None

