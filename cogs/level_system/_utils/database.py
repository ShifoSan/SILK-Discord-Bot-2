import asyncio
import copy
import logging
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

DB_NAME = "silk_level_system"
USERS_COLLECTION = "users"
CONFIGS_COLLECTION = "guild_configs"
DB_TIMEOUT = 3.0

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

_indexes_ready = False
_index_lock: asyncio.Lock | None = None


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


def is_db_available(bot) -> bool:
    return getattr(bot, "mongo_client", None) is not None


def _get_db(bot):
    client = getattr(bot, "mongo_client", None)
    if client is None:
        return None
    return client[DB_NAME]


async def ensure_indexes(bot) -> bool:
    global _indexes_ready, _index_lock
    if not is_db_available(bot):
        return False
    if _indexes_ready:
        return True

    if _index_lock is None:
        _index_lock = asyncio.Lock()

    async with _index_lock:
        if _indexes_ready:
            return True
        db = _get_db(bot)
        if db is None:
            return False
        try:
            async def _create() -> None:
                configs = db[CONFIGS_COLLECTION]
                users = db[USERS_COLLECTION]
                await configs.create_index([("guild_id", 1)], unique=True)
                await users.create_index([("guild_id", 1), ("user_id", 1)], unique=True)
                await users.create_index([("guild_id", 1), ("in_server", 1), ("xp", -1)])
                await users.create_index([("guild_id", 1), ("in_server", 1), ("vc_xp", -1)])

            await asyncio.wait_for(_create(), timeout=DB_TIMEOUT)
            _indexes_ready = True
            return True
        except (PyMongoError, asyncio.TimeoutError) as exc:
            logger.warning("Failed to create level system indexes: %s", exc)
            return False


async def get_guild_config(bot, guild_id: int) -> dict:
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
        return {**defaults, **(doc or {})}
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
    base_filter = {"guild_id": guild_id, "user_id": user_id}
    query: dict = dict(base_filter)
    if cooldown_field and cooldown_seconds > 0:
        cutoff = now_utc - timedelta(seconds=cooldown_seconds)
        query["$or"] = [
            {cooldown_field: None},
            {cooldown_field: {"$exists": False}},
            {cooldown_field: {"$lte": cutoff}},
        ]

    inc_fields: dict[str, int] = {"xp": xp_gain}
    if vc_xp_gain:
        inc_fields["vc_xp"] = vc_xp_gain

    set_fields: dict = {"in_server": True}
    if cooldown_field:
        set_fields[cooldown_field] = now_utc
    if extra_set:
        set_fields.update(extra_set)

    update_doc = {"$inc": inc_fields, "$set": set_fields}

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
                    update_doc,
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
                        {"level": {"$lt": new_level}},
                        {"level": {"$exists": False}},
                    ],
                },
                {"$set": {"level": new_level}},
                return_document=ReturnDocument.AFTER,
            ),
            timeout=DB_TIMEOUT,
        )
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning(
            "Failed to claim level-up for guild=%s user=%s level=%s: %s",
            guild_id,
            user_id,
            new_level,
            exc,
        )
        return None


async def set_member_in_server(bot, guild_id: int, user_id: int, in_server: bool) -> bool:
    if not await ensure_indexes(bot):
        return False
    db = _get_db(bot)
    if db is None:
        return False
    try:
        await asyncio.wait_for(
            db[USERS_COLLECTION].update_one(
                {"guild_id": guild_id, "user_id": user_id},
                {"$set": {"in_server": in_server}},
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
    sort_field = "vc_xp" if sort_by_vc else "xp"
    try:
        cursor = (
            db[USERS_COLLECTION]
            .find({"guild_id": guild_id, "in_server": True})
            .sort([(sort_field, -1), ("user_id", 1)])
            .skip(skip)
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
                resolved_score = user.get(sort_field, 0)
            count = await db[USERS_COLLECTION].count_documents(
                {
                    "guild_id": guild_id,
                    "in_server": True,
                    sort_field: {"$gt": resolved_score},
                }
            )
            return count + 1

        return await asyncio.wait_for(_rank(), timeout=DB_TIMEOUT)
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to compute rank for guild=%s user=%s: %s", guild_id, user_id, exc)
        return None
