import asyncio
from datetime import datetime, timezone
import logging

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

DB_NAME = "silk_bot"
CASES_COLLECTION = "mod_cases"
COUNTERS_COLLECTION = "mod_counters"
LOCK_STATES_COLLECTION = "mod_lock_states"
DB_TIMEOUT = 3.0

logger = logging.getLogger(__name__)

_indexes_ready = False
_index_lock: asyncio.Lock | None = None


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
                cases = db[CASES_COLLECTION]
                await cases.create_index([("guild_id", 1), ("user_id", 1)])
                await cases.create_index([("guild_id", 1), ("case_id", 1)], unique=True)

            await asyncio.wait_for(_create(), timeout=DB_TIMEOUT)
            _indexes_ready = True
            return True
        except (PyMongoError, asyncio.TimeoutError) as exc:
            logger.warning("Failed to create moderation indexes: %s", exc)
            return False


async def log_case(
    bot,
    guild_id: int,
    action: str,
    target_id: int,
    mod_id: int,
    reason: str | None,
    duration: str | None = None,
) -> int | None:
    if not await ensure_indexes(bot):
        return None
    db = _get_db(bot)
    if db is None:
        return None
    try:
        async def _write() -> int | None:
            counter = await db[COUNTERS_COLLECTION].find_one_and_update(
                {"_id": guild_id},
                {"$inc": {"seq": 1}},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
            if not counter or "seq" not in counter:
                logger.warning("Counter update returned no sequence for guild=%s", guild_id)
                return None
            case_id = int(counter["seq"])
            await db[CASES_COLLECTION].insert_one(
                {
                    "guild_id": guild_id,
                    "case_id": case_id,
                    "action": action,
                    "user_id": target_id,
                    "target_id": target_id,
                    "mod_id": mod_id,
                    "reason": reason or "No reason provided",
                    "duration": duration,
                    "created_at": datetime.now(timezone.utc),
                }
            )
            return case_id

        return await asyncio.wait_for(_write(), timeout=DB_TIMEOUT)
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to log mod case for guild=%s action=%s: %s", guild_id, action, exc)
        return None


async def get_warnings(bot, guild_id: int, user_id: int) -> list[dict] | None:
    if not await ensure_indexes(bot):
        return None
    db = _get_db(bot)
    if db is None:
        return None
    try:
        cursor = (
            db[CASES_COLLECTION]
            .find({"guild_id": guild_id, "user_id": user_id, "action": "warn"})
            .sort("case_id", 1)
        )
        return await asyncio.wait_for(cursor.to_list(length=None), timeout=DB_TIMEOUT)
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to fetch warnings for guild=%s user=%s: %s", guild_id, user_id, exc)
        return None


async def get_case(bot, guild_id: int, case_id: int) -> dict | None:
    if not await ensure_indexes(bot):
        return None
    db = _get_db(bot)
    if db is None:
        return None
    try:
        return await asyncio.wait_for(
            db[CASES_COLLECTION].find_one({"guild_id": guild_id, "case_id": case_id}),
            timeout=DB_TIMEOUT,
        )
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to fetch mod case guild=%s case_id=%s: %s", guild_id, case_id, exc)
        return None


async def delete_case(
    bot,
    guild_id: int,
    case_id: int,
    *,
    action: str | None = None,
) -> dict | None:
    if not await ensure_indexes(bot):
        return None
    db = _get_db(bot)
    if db is None:
        return None
    query: dict = {"guild_id": guild_id, "case_id": case_id}
    if action is not None:
        query["action"] = action
    try:
        return await asyncio.wait_for(
            db[CASES_COLLECTION].find_one_and_delete(query),
            timeout=DB_TIMEOUT,
        )
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to delete mod case guild=%s case_id=%s: %s", guild_id, case_id, exc)
        return None


async def save_lock_overwrite(
    bot,
    guild_id: int,
    channel_id: int,
    send_messages: bool | None,
) -> bool:
    if not await ensure_indexes(bot):
        return False
    db = _get_db(bot)
    if db is None:
        return False
    doc_id = f"{guild_id}:{channel_id}"
    try:
        await asyncio.wait_for(
            db[LOCK_STATES_COLLECTION].update_one(
                {"_id": doc_id},
                {
                    "$set": {
                        "guild_id": guild_id,
                        "channel_id": channel_id,
                        "send_messages": send_messages,
                        "locked_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            ),
            timeout=DB_TIMEOUT,
        )
        return True
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to save lock overwrite for %s: %s", doc_id, exc)
        return False


async def pop_lock_overwrite(
    bot,
    guild_id: int,
    channel_id: int,
) -> tuple[bool, bool | None]:
    if not await ensure_indexes(bot):
        return (False, None)
    db = _get_db(bot)
    if db is None:
        return (False, None)
    doc_id = f"{guild_id}:{channel_id}"
    try:
        doc = await asyncio.wait_for(
            db[LOCK_STATES_COLLECTION].find_one_and_delete({"_id": doc_id}),
            timeout=DB_TIMEOUT,
        )
        if doc is None:
            return (False, None)
        return (True, doc.get("send_messages"))
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logger.warning("Failed to pop lock overwrite for %s: %s", doc_id, exc)
        return (False, None)
