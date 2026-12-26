#!/usr/bin/env python3
"""Sync AoT:R item values from aotrevolution.com into MongoDB (silk_bot.value_list).

Uses silk_bot.value_list_meta to track the latest API fingerprint so scheduled runs
skip redundant writes unless the /changes feed (value_history / meta.updated / payload)
changed, at least 24 hours elapsed since the last full sync, or --force is supplied.

Pure helper functions are intentionally importable without MongoDB or network access.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import math
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

logger = logging.getLogger("auto_update")

PRIMARY_API_URL = "https://aotrevolution.com/api/items/bootstrap"
FALLBACK_API_URL = "https://aotrevolution.com/api/items"
USER_AGENT = "Mozilla/5.0 (compatible; SilkBotAutoUpdater/1.0)"

DEFAULT_VIZARD_KEYS = 900.0
DEFAULT_SCROLL_KEYS = 2.5

DB_NAME = "silk_bot"
VALUE_LIST_COLLECTION = "value_list"
META_COLLECTION = "value_list_meta"
META_DOC_ID = "aotrevolution_sync"

MAX_SYNC_AGE_HOURS = 24.0
DEFAULT_TIMEOUT = 20.0
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF = 1.0
DEFAULT_MIN_ITEMS = 50
DEFAULT_ENV_FILE = Path(__file__).resolve().parent / ".env"

# Map normalized API category tokens to the 8 canonical silk_bot DB categories.
CATEGORY_TOKEN_MAP: dict[str, str] = {
    "artifacts": "Artifact",
    "artifact": "Artifact",
    "perks": "Perks",
    "perk": "Perks",
    "family": "Family",
    "gamepasses": "Robux Items",
    "gamepass": "Robux Items",
    "robux items": "Robux Items",
    "leaderboard": "Leaderboard",
    "raid drops": "Raid & Mission Drops",
    "mission drops": "Raid & Mission Drops",
    "raid & mission drops": "Raid & Mission Drops",
    "shifting": "Raid & Mission Drops",
    "market": "Shop",
    "shop": "Shop",
    "anime crates": "Cosmetics",
    "blade burst": "Cosmetics",
    "scout fashion": "Cosmetics",
    "event": "Cosmetics",
    "events": "Cosmetics",
    "battle pass": "Cosmetics",
    "achievements": "Cosmetics",
    "daily login": "Cosmetics",
    "waves": "Cosmetics",
    "cosmetics": "Cosmetics",
}

# Specificity order used when a multi-category API string spans >1 DB category.
CATEGORY_PRIORITY: tuple[str, ...] = (
    "Artifact",
    "Perks",
    "Family",
    "Robux Items",
    "Leaderboard",
    "Raid & Mission Drops",
    "Shop",
    "Cosmetics",
)

_TAX_SUFFIX_MULTIPLIERS: dict[str, Decimal] = {
    "k": Decimal("1000"),
    "m": Decimal("1000000"),
    "b": Decimal("1000000000"),
}

_TAX_PATTERN = re.compile(
    r"^\s*"
    r"(?P<low_num>[\d,]+(?:\.\d+)?)\s*(?P<low_suf>[kmb])?"
    r"(?:\s*(?:[-–—]|to)\s*(?P<high_num>[\d,]+(?:\.\d+)?)\s*(?P<high_suf>[kmb])?)?"
    r"\s*(?P<unit>gold|gems?)?"
    r"\s*$",
    re.IGNORECASE,
)

_PERK_LVL10_RE = re.compile(r"(?:perk\s*\+\s*10\b|\blvl[_\s]*10\b)", re.IGNORECASE)
_PERK_LVL0_RE = re.compile(r"(?:perk\s*\+\s*0\b|\blvl[_\s]*0\b)", re.IGNORECASE)

# Explicit DB-name -> API-id aliases for legacy typos whose slugs don't match 1-to-1.
KNOWN_ITEM_ALIASES: dict[str, str] = {
    "miliary attire": "military-attire",
    "susanno's wings": "susanoo-s-wings",
}

# Rates preserved when the API reports only generic trend="stable".
_PRESERVED_STABLE_RATES: frozenset[str] = frozenset({"overpriced", "unstable"})

_NORMALIZED_ITEM_FIELDS = (
    "id",
    "name",
    "category",
    "subcat",
    "rarity",
    "demand",
    "value",
    "prev",
    "trend",
    "tax",
    "na",
    "oc",
    "value_text",
)
_NORMALIZED_META_FIELDS = (
    "vizard_keys",
    "scroll_keys",
    "updated",
    "currency",
    "source",
)


def parse_env_file(env_path: str | Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file without external dependencies."""
    values: dict[str, str] = {}
    path = Path(env_path)
    if not path.is_file():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        else:
            # Strip trailing inline comments for unquoted values.
            hash_idx = val.find(" #")
            if hash_idx != -1:
                val = val[:hash_idx].rstrip()
        values[key] = val
    return values


def load_mongo_uri(env_file: str | Path | None = None) -> str:
    """Load MONGO_URI from os.environ first, falling back to an .env file."""
    env_uri = os.environ.get("MONGO_URI", "").strip()
    if env_uri:
        return env_uri

    target = Path(env_file) if env_file else DEFAULT_ENV_FILE
    parsed = parse_env_file(target)
    file_uri = parsed.get("MONGO_URI", "").strip()
    if file_uri:
        return file_uri

    raise RuntimeError(
        f"MONGO_URI is not set in environment and was not found in {target}"
    )


def redact_secret(text: str, secret: str | None) -> str:
    """Remove sensitive URI/password substrings from error messages before logging."""
    result = str(text)
    if secret:
        result = result.replace(secret, "<REDACTED>")
        # Also redact the userinfo portion if the driver echoed a fragment.
        match = re.search(r"://([^/@\s]+)@", secret)
        if match:
            userinfo = match.group(1)
            result = result.replace(userinfo, "<REDACTED>")
            if ":" in userinfo:
                _, pwd = userinfo.split(":", 1)
                if len(pwd) >= 4:
                    result = result.replace(pwd, "<REDACTED>")
    return result


def is_number(value: Any) -> bool:
    """Return True for finite int/float values (excluding bool)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def clean_number(value: Any, decimals: int | None = None) -> int | float | None:
    """Normalize numeric values, returning int when mathematically whole."""
    if not is_number(value):
        return None
    fval = float(value)
    if decimals is not None:
        fval = round(fval, decimals)
    if fval == 0:
        return 0
    if fval.is_integer():
        return int(fval)
    return fval


def _decimal_to_num(dec: Decimal) -> int | float:
    """Convert a Decimal to int if whole, otherwise float."""
    if dec == dec.to_integral_value():
        return int(dec)
    return float(dec)


def values_equal(a: Any, b: Any) -> bool:
    """Deep equality treating int/float with equal value as identical, excluding bool==int."""
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if is_number(a) and is_number(b):
        return math.isclose(float(a), float(b), rel_tol=1e-12, abs_tol=1e-12)
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return False
        return all(values_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return False
        return all(values_equal(x, y) for x, y in zip(a, b))
    return a == b


def normalize_name(name: Any) -> str:
    """Return lowercased trimmed item name for case-insensitive matching."""
    if not isinstance(name, str):
        return ""
    return name.strip().lower()


def slugify_name(name: Any) -> str:
    """Convert an item name into an API-style hyphenated slug id."""
    if not isinstance(name, str):
        return ""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def parse_iso_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp or datetime into a UTC-aware datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _scale_decimal(num_str: str, suffix: str | None) -> Decimal | None:
    cleaned = num_str.replace(",", "")
    try:
        val = Decimal(cleaned)
    except InvalidOperation:
        return None
    if suffix:
        mult = _TAX_SUFFIX_MULTIPLIERS.get(suffix.lower())
        if mult is None:
            return None
        val *= mult
    return val


def parse_tax_range(
    tax_raw: Any,
) -> tuple[int | float | None, int | float | None, str | None]:
    """Parse an API tax string into (lower_bound, upper_bound, unit).

    unit is 'gold', 'gem', or None if missing/unparseable.
    Unitless values default to 'gold'. Single values return (v, v, unit).
    """
    if tax_raw is None:
        return None, None, None
    if is_number(tax_raw):
        num = clean_number(tax_raw)
        if num is None or num < 0:
            return None, None, None
        return num, num, "gold"
    if not isinstance(tax_raw, str):
        return None, None, None
    text = tax_raw.strip()
    if not text:
        return None, None, None

    match = _TAX_PATTERN.match(text)
    if not match:
        return None, None, None

    low_dec = _scale_decimal(match.group("low_num"), match.group("low_suf"))
    if low_dec is None or low_dec < 0:
        return None, None, None

    high_num = match.group("high_num")
    if high_num:
        high_dec = _scale_decimal(high_num, match.group("high_suf"))
        if high_dec is None or high_dec < 0:
            return None, None, None
    else:
        high_dec = low_dec

    unit_raw = (match.group("unit") or "").lower()
    unit = "gem" if unit_raw.startswith("gem") else "gold"
    return _decimal_to_num(low_dec), _decimal_to_num(high_dec), unit


def parse_tax(tax_raw: Any) -> tuple[int | float | None, int | float | None]:
    """Parse an API tax string into (Tax_Gold, Tax_Gem).

    - Supports commas, decimals, k/m/b suffixes, and case-insensitive gold/gem/gems.
    - Ranges (e.g. '384k-768k Gold') return the lower bound (384000, None).
    - Unitless numeric strings (e.g. '58k') default to Gold.
    - Missing or unparseable values return (None, None).
    """
    low, _high, unit = parse_tax_range(tax_raw)
    if unit is None:
        return None, None
    if unit == "gem":
        return None, low
    return low, None


def extract_meta_rates(meta: dict[str, Any] | None) -> tuple[float, float]:
    """Extract (vizard_keys, scroll_keys) from API meta with safe defaults."""
    meta = meta or {}
    viz = meta.get("vizard_keys")
    scroll = meta.get("scroll_keys")
    vizard_keys = float(viz) if is_number(viz) and float(viz) > 0 else DEFAULT_VIZARD_KEYS
    scroll_keys = (
        float(scroll) if is_number(scroll) and float(scroll) > 0 else DEFAULT_SCROLL_KEYS
    )
    return vizard_keys, scroll_keys


def compute_derived_values(
    value: Any,
    vizard_keys: Any,
    scroll_keys: Any,
    na: bool = False,
    oc: bool = False,
) -> tuple[int | float | None, int | float | None, int | float | None]:
    """Compute (Value_Key, Value_Viz, Value_Scroll) with zero/None/NA/OC guards."""
    if na or oc or not is_number(value):
        return None, None, None
    raw_val = float(value)
    val_key = clean_number(raw_val)

    val_viz: int | float | None = None
    if is_number(vizard_keys) and float(vizard_keys) > 0:
        val_viz = clean_number(raw_val / float(vizard_keys), decimals=6)

    val_scroll: int | float | None = None
    if is_number(scroll_keys) and float(scroll_keys) > 0:
        val_scroll = clean_number(raw_val / float(scroll_keys), decimals=6)

    return val_key, val_viz, val_scroll


def derive_rate_of_change(
    trend: Any,
    value: Any,
    prev: Any,
    na: bool = False,
    existing_rate: Any = None,
) -> str:
    """Derive DB 'Rate Of Change' from API trend, value, and prev.

    Preserves existing 'Overpriced' / 'Unstable' labels when the API reports only
    generic trend='stable' (or omits trend).
    """
    trend_str = trend.strip() if isinstance(trend, str) else ""
    if trend_str and trend_str.lower() != "stable":
        return trend_str.title()

    if isinstance(existing_rate, str):
        existing_clean = existing_rate.strip()
        if existing_clean.lower() in _PRESERVED_STABLE_RATES:
            return existing_clean.title()

    if not na and is_number(value) and is_number(prev):
        fval = float(value)
        fprev = float(prev)
        if fval > fprev:
            return "Rising"
        if fval < fprev:
            return "Dropping"
    return "Stable"


def map_api_categories(raw_category: Any) -> list[str]:
    """Map an API category string (possibly comma-separated) to ordered DB categories."""
    if not isinstance(raw_category, str) or not raw_category.strip():
        return ["Cosmetics"]

    mapped: set[str] = set()
    unknown_tokens: list[str] = []
    for token in raw_category.split(","):
        norm = token.strip().lower()
        if not norm:
            continue
        db_cat = CATEGORY_TOKEN_MAP.get(norm)
        if db_cat:
            mapped.add(db_cat)
        else:
            unknown_tokens.append(token.strip())

    if not mapped:
        logger.warning(
            "Unknown API category %r; defaulting to 'Cosmetics'", raw_category
        )
        return ["Cosmetics"]
    if unknown_tokens:
        logger.debug(
            "Ignoring unrecognized category token(s) %s inside %r",
            unknown_tokens,
            raw_category,
        )

    return [cat for cat in CATEGORY_PRIORITY if cat in mapped]


def map_api_category(raw_category: Any) -> str:
    """Return the single highest-priority canonical DB category for an API category string."""
    return map_api_categories(raw_category)[0]


def normalize_demand(demand: Any) -> int | None:
    """Normalize API demand to int or None."""
    if not is_number(demand):
        return None
    fval = float(demand)
    if fval.is_integer():
        return int(fval)
    return int(round(fval))


def normalize_rarity(rarity: Any) -> str | None:
    """Normalize API rarity preserving values including 'Divine'."""
    if not isinstance(rarity, str):
        return None
    text = rarity.strip()
    return text if text else None


def perk_level(api_item: dict[str, Any]) -> str | None:
    """Return 'Lvl_0' or 'Lvl_10' for Perk +0 / Perk +10 API items, else None."""
    if "Perks" not in map_api_categories(api_item.get("category")):
        return None
    subcat = api_item.get("subcat")
    if not isinstance(subcat, str):
        return None
    if _PERK_LVL10_RE.search(subcat):
        return "Lvl_10"
    if _PERK_LVL0_RE.search(subcat):
        return "Lvl_0"
    return None


def validate_api_items(items: Any, min_items: int = 1) -> list[dict[str, Any]]:
    """Validate that fetched API items form a non-empty, sane list of dicts."""
    if not isinstance(items, list):
        raise ValueError(f"Expected items list, got {type(items).__name__}")
    if len(items) < min_items:
        raise ValueError(
            f"API returned too few items ({len(items)} < minimum {min_items})"
        )

    valid: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if isinstance(name, str) and name.strip():
            valid.append(item)

    if not valid or len(valid) < min_items:
        raise ValueError(
            f"API returned too few valid named items ({len(valid)} < minimum {min_items})"
        )
    if len(valid) / len(items) < 0.9:
        raise ValueError(
            f"API payload failed sanity check: only {len(valid)}/{len(items)} items have valid names"
        )
    return valid


def fetch_json(
    url: str,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    backoff: float = DEFAULT_BACKOFF,
) -> Any:
    """Fetch and decode JSON from url with User-Agent, timeout, and exponential backoff."""
    last_exc: Exception | None = None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Accept-Encoding": "gzip, identity",
    }

    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                if status >= 400:
                    raise urllib.error.HTTPError(
                        url, status, f"HTTP {status}", resp.headers, None
                    )
                raw = resp.read()
                encoding = (resp.headers.get("Content-Encoding") or "").lower()
                if "gzip" in encoding:
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                delay = backoff * (2 ** (attempt - 1))
                logger.warning(
                    "Fetch failed for %s (attempt %d/%d): %s; retrying in %.1fs",
                    url,
                    attempt,
                    retries,
                    exc,
                    delay,
                )
                time.sleep(delay)
            else:
                logger.warning(
                    "Fetch failed for %s (attempt %d/%d): %s",
                    url,
                    attempt,
                    retries,
                    exc,
                )

    raise RuntimeError(f"Failed to fetch {url} after {retries} attempts: {last_exc}")


def fetch_api_payload(
    primary_url: str = PRIMARY_API_URL,
    fallback_url: str = FALLBACK_API_URL,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    backoff: float = DEFAULT_BACKOFF,
    min_items: int = DEFAULT_MIN_ITEMS,
) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    """Fetch API items and meta from bootstrap, falling back to /api/items."""
    try:
        data = fetch_json(primary_url, timeout=timeout, retries=retries, backoff=backoff)
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            items = validate_api_items(data["items"], min_items=min_items)
            meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
            return items, meta, primary_url
        raise ValueError("Bootstrap payload did not contain an 'items' list")
    except Exception as exc:
        logger.warning(
            "Primary endpoint %s unusable (%s); falling back to %s",
            primary_url,
            exc,
            fallback_url,
        )

    fallback_data = fetch_json(
        fallback_url, timeout=timeout, retries=retries, backoff=backoff
    )
    if isinstance(fallback_data, list):
        items = validate_api_items(fallback_data, min_items=min_items)
        return items, {}, fallback_url
    if isinstance(fallback_data, dict) and isinstance(fallback_data.get("items"), list):
        items = validate_api_items(fallback_data["items"], min_items=min_items)
        meta = (
            fallback_data.get("meta")
            if isinstance(fallback_data.get("meta"), dict)
            else {}
        )
        return items, meta, fallback_url

    raise RuntimeError(
        f"Fallback endpoint {fallback_url} did not return a valid items list"
    )


def _canonical_history(history: Any) -> list[dict[str, Any]]:
    if not isinstance(history, list):
        return []
    entries: list[dict[str, Any]] = []
    for entry in history:
        if not isinstance(entry, dict):
            continue
        ts = str(entry.get("t") or "").strip()
        val = clean_number(entry.get("v"))
        entries.append({"t": ts, "v": val})
    entries.sort(key=lambda e: (e["t"], "" if e["v"] is None else str(e["v"])))
    return entries


def compute_fingerprint(
    items: list[dict[str, Any]], meta: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Compute a deterministic change-detection fingerprint for API items + meta."""
    meta = meta or {}
    latest_dt: datetime | None = None
    latest_ts = ""

    normalized_items: list[dict[str, Any]] = []
    for item in items:
        history = _canonical_history(item.get("value_history"))
        for entry in history:
            ts = entry["t"]
            if not ts:
                continue
            dt = parse_iso_datetime(ts)
            if dt is not None:
                if latest_dt is None or dt > latest_dt or (dt == latest_dt and ts > latest_ts):
                    latest_dt = dt
                    latest_ts = ts
            elif latest_dt is None and ts > latest_ts:
                latest_ts = ts

        norm_item = {k: item.get(k) for k in _NORMALIZED_ITEM_FIELDS}
        if is_number(norm_item["value"]):
            norm_item["value"] = clean_number(norm_item["value"])
        if is_number(norm_item["prev"]):
            norm_item["prev"] = clean_number(norm_item["prev"])
        if is_number(norm_item["demand"]):
            norm_item["demand"] = clean_number(norm_item["demand"])
        norm_item["value_history"] = history
        normalized_items.append(norm_item)

    normalized_items.sort(
        key=lambda x: (
            str(x.get("id") or ""),
            normalize_name(x.get("name")),
            str(x.get("category") or ""),
            str(x.get("subcat") or ""),
        )
    )

    normalized_meta = {k: meta.get(k) for k in _NORMALIZED_META_FIELDS}
    if is_number(normalized_meta["vizard_keys"]):
        normalized_meta["vizard_keys"] = clean_number(normalized_meta["vizard_keys"])
    if is_number(normalized_meta["scroll_keys"]):
        normalized_meta["scroll_keys"] = clean_number(normalized_meta["scroll_keys"])
    canonical_payload = {"meta": normalized_meta, "items": normalized_items}
    encoded = json.dumps(
        canonical_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    payload_sha256 = hashlib.sha256(encoded).hexdigest()

    return {
        "latest_history_ts": latest_ts,
        "meta_updated": str(meta.get("updated") or "").strip(),
        "item_count": len(items),
        "payload_sha256": payload_sha256,
    }


def should_run_sync(
    prior_state: dict[str, Any] | None,
    fingerprint: dict[str, Any],
    now: datetime | None = None,
    force: bool = False,
    max_age_hours: float = MAX_SYNC_AGE_HOURS,
) -> tuple[bool, str]:
    """Decide whether a full sync should run based on prior meta state and fingerprint."""
    if force:
        return True, "forced via --force"
    if not prior_state:
        return True, "no prior sync state"

    prior_fp = prior_state.get("fingerprint")
    if not isinstance(prior_fp, dict):
        return True, "prior sync fingerprint missing"

    checks = (
        ("latest_history_ts", "latest value_history timestamp changed"),
        ("meta_updated", "meta.updated changed"),
        ("item_count", "item count changed"),
        ("payload_sha256", "payload hash changed"),
    )
    for key, reason in checks:
        if prior_fp.get(key) != fingerprint.get(key):
            return True, reason

    current_time = parse_iso_datetime(now) if now is not None else datetime.now(timezone.utc)
    if current_time is None:
        current_time = datetime.now(timezone.utc)

    last_sync_dt = parse_iso_datetime(prior_state.get("last_full_sync_at"))
    if last_sync_dt is None:
        return True, "last_full_sync_at missing or invalid"

    if (current_time - last_sync_dt) >= timedelta(hours=max_age_hours):
        return True, f"refresh interval elapsed (>={max_age_hours:g}h)"

    return False, "up to date"


def _apply_tax_fields(
    api_tax: Any,
    existing_doc: dict[str, Any] | None,
) -> tuple[Any, Any]:
    """Resolve (Tax_Gold, Tax_Gem) preserving existing DB values when API tax is absent."""
    low, high, unit = parse_tax_range(api_tax)
    existing_gold = existing_doc.get("Tax_Gold") if existing_doc else None
    existing_gem = existing_doc.get("Tax_Gem") if existing_doc else None

    if unit is None:
        return existing_gold, existing_gem

    if unit == "gem":
        if isinstance(existing_gem, dict) and {"Min", "Max"}.issubset(existing_gem.keys()):
            return None, {"Min": low, "Max": high}
        return None, low

    # Preserve existing Min/Max dict schema (used by Artifact docs in silk_bot).
    if isinstance(existing_gold, dict) and {"Min", "Max"}.issubset(existing_gold.keys()):
        return {"Min": low, "Max": high}, None
    return low, None


def _resolve_demand(
    api_item: dict[str, Any],
    existing_doc: dict[str, Any] | None = None,
) -> Any:
    """Resolve Demand, avoiding overwriting existing values with placeholder 0 on oc=True."""
    demand = normalize_demand(api_item.get("demand"))
    if bool(api_item.get("oc")) and (demand is None or demand == 0):
        if existing_doc is not None and existing_doc.get("Demand") is not None:
            return existing_doc["Demand"]
        return None
    return demand


def build_single_updates(
    api_item: dict[str, Any],
    vizard_keys: float,
    scroll_keys: float,
    existing_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build update fields for a matched non-merged DB document."""
    na = bool(api_item.get("na"))
    oc = bool(api_item.get("oc"))
    unpriced = na or oc
    val_key, val_viz, val_scroll = compute_derived_values(
        api_item.get("value"), vizard_keys, scroll_keys, na=na, oc=oc
    )
    demand = _resolve_demand(api_item, existing_doc)
    existing_rate = existing_doc.get("Rate Of Change") if existing_doc else None
    rate = derive_rate_of_change(
        api_item.get("trend"),
        api_item.get("value"),
        api_item.get("prev"),
        na=unpriced,
        existing_rate=existing_rate,
    )
    tax_gold, tax_gem = _apply_tax_fields(api_item.get("tax"), existing_doc)

    fields: dict[str, Any] = {
        "Demand": demand,
        "Value_Key": val_key,
        "Value_Viz": val_viz,
        "Value_Scroll": val_scroll,
        "Rate Of Change": rate,
        "Tax_Gold": tax_gold,
        "Tax_Gem": tax_gem,
    }

    if existing_doc is not None:
        if not existing_doc.get("Category"):
            fields["Category"] = map_api_category(api_item.get("category"))
        if existing_doc.get("Rarity") is None:
            api_rarity = normalize_rarity(api_item.get("rarity"))
            if api_rarity is not None:
                fields["Rarity"] = api_rarity

    api_id = api_item.get("id")
    if isinstance(api_id, str) and api_id.strip():
        fields["source_id"] = api_id.strip()

    return fields


def _merge_level_dict(existing_val: Any, updates: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing_val) if isinstance(existing_val, dict) else {}
    for lvl in ("Lvl_0", "Lvl_10"):
        if lvl in updates:
            merged[lvl] = updates[lvl]
    return merged


def _derive_perk_pair_rate(
    levels: dict[str, dict[str, Any]],
    existing_rate: Any = None,
) -> str:
    """Derive a single Rate Of Change for a Perk +0/+10 pair (preferring +10 if differing)."""
    explicit_trends: list[str] = []
    derived_rates: list[str] = []
    for lvl in ("Lvl_10", "Lvl_0"):
        item = levels.get(lvl)
        if item is None:
            continue
        trend_str = item.get("trend").strip() if isinstance(item.get("trend"), str) else ""
        if trend_str and trend_str.lower() != "stable":
            explicit_trends.append(trend_str.title())
        unpriced = bool(item.get("na")) or bool(item.get("oc"))
        derived_rates.append(
            derive_rate_of_change(
                item.get("trend"),
                item.get("value"),
                item.get("prev"),
                na=unpriced,
                existing_rate=None,
            )
        )
    if explicit_trends:
        return explicit_trends[0]
    if isinstance(existing_rate, str):
        existing_clean = existing_rate.strip()
        if existing_clean.lower() in _PRESERVED_STABLE_RATES:
            return existing_clean.title()
    for r in derived_rates:
        if r != "Stable":
            return r
    return derived_rates[0] if derived_rates else "Stable"


def build_perk_pair_updates(
    levels: dict[str, dict[str, Any]],
    vizard_keys: float,
    scroll_keys: float,
    existing_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build merged Lvl_0/Lvl_10 update fields for a DB Perks document."""
    vk_updates: dict[str, Any] = {}
    vv_updates: dict[str, Any] = {}
    vs_updates: dict[str, Any] = {}
    sid_updates: dict[str, Any] = {}
    parsed_any_tax = False

    existing_vk = existing_doc.get("Value_Key") if existing_doc else None
    existing_vv = existing_doc.get("Value_Viz") if existing_doc else None
    existing_vs = existing_doc.get("Value_Scroll") if existing_doc else None
    existing_tg = existing_doc.get("Tax_Gold") if existing_doc else None
    existing_tgem = existing_doc.get("Tax_Gem") if existing_doc else None
    existing_sid = existing_doc.get("source_id") if existing_doc else None

    next_tg: dict[str, Any] = dict(existing_tg) if isinstance(existing_tg, dict) else {}
    next_tgem: dict[str, Any] = dict(existing_tgem) if isinstance(existing_tgem, dict) else {}

    for lvl in ("Lvl_0", "Lvl_10"):
        item = levels.get(lvl)
        if item is None:
            continue
        na = bool(item.get("na"))
        oc = bool(item.get("oc"))
        vk, vv, vs = compute_derived_values(
            item.get("value"), vizard_keys, scroll_keys, na=na, oc=oc
        )
        vk_updates[lvl] = vk
        vv_updates[lvl] = vv
        vs_updates[lvl] = vs

        tg, tgem = parse_tax(item.get("tax"))
        if tg is not None:
            parsed_any_tax = True
            next_tg[lvl] = tg
            # Clear any stale opposite-unit tax for this level after a unit flip.
            next_tgem.pop(lvl, None)
        elif tgem is not None:
            parsed_any_tax = True
            next_tgem[lvl] = tgem
            next_tg.pop(lvl, None)

        api_id = item.get("id")
        if isinstance(api_id, str) and api_id.strip():
            sid_updates[lvl] = api_id.strip()

    if parsed_any_tax:
        tax_gold: Any = next_tg if next_tg else None
        tax_gem: Any = next_tgem if next_tgem else None
    else:
        tax_gold = existing_tg
        tax_gem = existing_tgem

    ref_item = levels.get("Lvl_10") or levels.get("Lvl_0") or {}
    demand = _resolve_demand(ref_item, existing_doc)
    existing_rate = existing_doc.get("Rate Of Change") if existing_doc else None
    rate = _derive_perk_pair_rate(levels, existing_rate=existing_rate)

    fields: dict[str, Any] = {
        "Demand": demand,
        "Value_Key": _merge_level_dict(existing_vk, vk_updates),
        "Value_Viz": _merge_level_dict(existing_vv, vv_updates),
        "Value_Scroll": _merge_level_dict(existing_vs, vs_updates),
        "Rate Of Change": rate,
        "Tax_Gold": tax_gold,
        "Tax_Gem": tax_gem,
    }
    if sid_updates:
        fields["source_id"] = _merge_level_dict(existing_sid, sid_updates)

    if existing_doc is not None:
        if not existing_doc.get("Category"):
            fields["Category"] = "Perks"
        if existing_doc.get("Rarity") is None:
            api_rarity = normalize_rarity(ref_item.get("rarity"))
            if api_rarity is not None:
                fields["Rarity"] = api_rarity

    return fields


def build_new_doc(
    api_item: dict[str, Any],
    vizard_keys: float,
    scroll_keys: float,
) -> dict[str, Any]:
    """Construct a brand-new DB document matching silk_bot.value_list schema."""
    updates = build_single_updates(api_item, vizard_keys, scroll_keys, existing_doc=None)
    doc: dict[str, Any] = {
        "Item": api_item["name"].strip(),
        "Category": map_api_category(api_item.get("category")),
        "Rarity": normalize_rarity(api_item.get("rarity")),
        "Demand": updates["Demand"],
        "Value_Key": updates["Value_Key"],
        "Value_Viz": updates["Value_Viz"],
        "Value_Scroll": updates["Value_Scroll"],
        "Rate Of Change": updates["Rate Of Change"],
        "Tax_Gold": updates["Tax_Gold"],
        "Tax_Gem": updates["Tax_Gem"],
    }
    if "source_id" in updates:
        doc["source_id"] = updates["source_id"]
    return doc


def build_new_perk_pair_doc(
    name: str,
    levels: dict[str, dict[str, Any]],
    vizard_keys: float,
    scroll_keys: float,
) -> dict[str, Any]:
    """Construct a brand-new merged Lvl_0/Lvl_10 Perk DB document."""
    ref_item = levels.get("Lvl_10") or levels.get("Lvl_0") or {}
    updates = build_perk_pair_updates(levels, vizard_keys, scroll_keys, existing_doc=None)
    doc: dict[str, Any] = {
        "Item": name.strip(),
        "Category": "Perks",
        "Rarity": normalize_rarity(ref_item.get("rarity")),
        "Demand": updates["Demand"],
        "Value_Key": updates["Value_Key"],
        "Value_Viz": updates["Value_Viz"],
        "Value_Scroll": updates["Value_Scroll"],
        "Rate Of Change": updates["Rate Of Change"],
        "Tax_Gold": updates["Tax_Gold"],
        "Tax_Gem": updates["Tax_Gem"],
    }
    if "source_id" in updates:
        doc["source_id"] = updates["source_id"]
    return doc


def compute_doc_diff(
    existing_doc: dict[str, Any], proposed_fields: dict[str, Any]
) -> dict[str, tuple[Any, Any]]:
    """Return {field: (old_value, new_value)} for fields that actually changed."""
    diff: dict[str, tuple[Any, Any]] = {}
    for key, new_val in proposed_fields.items():
        old_val = existing_doc.get(key)
        if not values_equal(old_val, new_val):
            diff[key] = (old_val, new_val)
    return diff


def _is_perk_doc(doc: dict[str, Any]) -> bool:
    return (doc.get("Category") or "").strip() == "Perks" or isinstance(
        doc.get("Value_Key"), dict
    )


def _categories_compatible(api_item: dict[str, Any], db_doc: dict[str, Any]) -> bool:
    """Prevent cross-category name collisions such as Black Flash (Aura) vs Black Flash (Perk)."""
    api_cats = set(map_api_categories(api_item.get("category")))
    db_cat = (db_doc.get("Category") or "").strip()
    if not db_cat:
        return True
    api_is_perk = "Perks" in api_cats
    db_is_perk = _is_perk_doc(db_doc)
    if api_is_perk != db_is_perk:
        return False
    return True


def build_sync_plan(
    api_items: list[dict[str, Any]],
    db_docs: list[dict[str, Any]],
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute inserts, updates, unchanged, skipped, and ambiguous actions without mutating DB."""
    vizard_keys, scroll_keys = extract_meta_rates(meta)

    updates: list[dict[str, Any]] = []
    inserts: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []

    consumed_api: set[int] = set()
    consumed_db: set[int] = set()

    def record_update(db_doc: dict[str, Any], proposed: dict[str, Any], match_kind: str) -> None:
        diff = compute_doc_diff(db_doc, proposed)
        if not diff:
            unchanged.append(
                {
                    "doc_id": db_doc.get("_id"),
                    "item": db_doc.get("Item"),
                    "category": db_doc.get("Category"),
                    "match_kind": match_kind,
                }
            )
            return
        value_changed = any(k != "source_id" for k in diff)
        updates.append(
            {
                "doc_id": db_doc.get("_id"),
                "item": db_doc.get("Item"),
                "category": db_doc.get("Category"),
                "set_fields": {k: v[1] for k, v in diff.items()},
                "diff": diff,
                "value_changed": value_changed,
                "match_kind": match_kind,
            }
        )

    # Index API items by stripped id (detecting any duplicate API ids).
    api_by_id: dict[str, list[int]] = defaultdict(list)
    for idx, item in enumerate(api_items):
        api_id = item.get("id")
        if isinstance(api_id, str) and api_id.strip():
            api_by_id[api_id.strip()].append(idx)

    # Pass 1: Deterministic source_id matching (supports both str and Lvl_0/Lvl_10 dict).
    db_by_str_sid: dict[str, list[int]] = defaultdict(list)
    for d_idx, doc in enumerate(db_docs):
        sid = doc.get("source_id")
        if isinstance(sid, str) and sid.strip():
            db_by_str_sid[sid.strip()].append(d_idx)

    for sid, d_indices in db_by_str_sid.items():
        if len(d_indices) > 1:
            info = {
                "reason": "duplicate DB source_id",
                "source_id": sid,
                "db_items": [db_docs[i].get("Item") for i in d_indices],
            }
            ambiguous.append(info)
            logger.warning("Ambiguous duplicate DB source_id %r: %s", sid, info["db_items"])
            consumed_db.update(d_indices)
            for a_idx in api_by_id.get(sid, []):
                consumed_api.add(a_idx)
                skipped.append(
                    {
                        "reason": info["reason"],
                        "api_id": api_items[a_idx].get("id"),
                        "name": api_items[a_idx].get("name"),
                        "category": api_items[a_idx].get("category"),
                    }
                )
            continue
        a_indices = api_by_id.get(sid, [])
        if len(a_indices) > 1:
            info = {
                "reason": "duplicate API id",
                "source_id": sid,
                "name": api_items[a_indices[0]].get("name"),
            }
            ambiguous.append(info)
            logger.warning("Ambiguous duplicate API id %r", sid)
            consumed_db.add(d_indices[0])
            for a_idx in a_indices:
                consumed_api.add(a_idx)
                skipped.append(
                    {
                        "reason": info["reason"],
                        "api_id": api_items[a_idx].get("id"),
                        "name": api_items[a_idx].get("name"),
                        "category": api_items[a_idx].get("category"),
                    }
                )
            continue
        if len(a_indices) == 1:
            d_idx = d_indices[0]
            a_idx = a_indices[0]
            consumed_db.add(d_idx)
            consumed_api.add(a_idx)
            proposed = build_single_updates(
                api_items[a_idx], vizard_keys, scroll_keys, existing_doc=db_docs[d_idx]
            )
            record_update(db_docs[d_idx], proposed, "source_id")

    for d_idx, doc in enumerate(db_docs):
        if d_idx in consumed_db:
            continue
        sid = doc.get("source_id")
        if not isinstance(sid, dict):
            continue
        matched_levels: dict[str, dict[str, Any]] = {}
        matched_a_indices: list[int] = []
        conflict = False
        conflict_a_indices: list[int] = []
        for lvl in ("Lvl_0", "Lvl_10"):
            lvl_id = sid.get(lvl)
            if not (isinstance(lvl_id, str) and lvl_id.strip()):
                continue
            a_indices = [i for i in api_by_id.get(lvl_id.strip(), []) if i not in consumed_api]
            if len(a_indices) > 1:
                conflict = True
                conflict_a_indices.extend(a_indices)
            elif len(a_indices) == 1:
                matched_levels[lvl] = api_items[a_indices[0]]
                matched_a_indices.append(a_indices[0])
        if conflict:
            info = {
                "reason": "conflicting API ids for DB Perk source_id dict",
                "name": doc.get("Item"),
                "source_id": sid,
            }
            ambiguous.append(info)
            logger.warning("Ambiguous Perk source_id dict for %r: %s", doc.get("Item"), sid)
            consumed_db.add(d_idx)
            for a_idx in set(conflict_a_indices + matched_a_indices):
                consumed_api.add(a_idx)
                skipped.append(
                    {
                        "reason": info["reason"],
                        "api_id": api_items[a_idx].get("id"),
                        "name": api_items[a_idx].get("name"),
                        "category": api_items[a_idx].get("category"),
                    }
                )
            continue
        if matched_levels:
            consumed_db.add(d_idx)
            for a_idx in matched_a_indices:
                consumed_api.add(a_idx)
            proposed = build_perk_pair_updates(
                matched_levels, vizard_keys, scroll_keys, existing_doc=doc
            )
            record_update(doc, proposed, "source_id_perk_pair")

    # Pass 2: Legacy Perk +0 / +10 pairing against DB Perks docs (without source_id yet).
    api_perks_by_name: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for a_idx, item in enumerate(api_items):
        if a_idx in consumed_api:
            continue
        lvl = perk_level(item)
        if lvl is None:
            continue
        api_perks_by_name[normalize_name(item.get("name"))][lvl].append(a_idx)

    for norm_name, by_lvl in api_perks_by_name.items():
        if not norm_name:
            continue
        db_perk_candidates = [
            d_idx
            for d_idx, doc in enumerate(db_docs)
            if d_idx not in consumed_db
            and normalize_name(doc.get("Item")) == norm_name
            and _is_perk_doc(doc)
        ]

        # Skip any level with duplicate API entries to avoid overwriting arbitrarily
        # and mark them consumed so they do not double-log or mis-match in later passes.
        levels_clean: dict[str, int] = {}
        lvl_conflict = False
        for lvl, idxs in by_lvl.items():
            if len(idxs) > 1:
                lvl_conflict = True
                info = {
                    "reason": f"multiple API items for {norm_name} {lvl}",
                    "name": api_items[idxs[0]].get("name"),
                    "api_ids": [api_items[i].get("id") for i in idxs],
                }
                ambiguous.append(info)
                logger.warning("Ambiguous duplicate Perk level: %s", info)
            else:
                levels_clean[lvl] = idxs[0]
        if lvl_conflict:
            for d_idx in db_perk_candidates:
                consumed_db.add(d_idx)
            for idxs in by_lvl.values():
                for a_idx in idxs:
                    consumed_api.add(a_idx)
                    skipped.append(
                        {
                            "reason": f"conflicting duplicate Perk entries for {norm_name}",
                            "api_id": api_items[a_idx].get("id"),
                            "name": api_items[a_idx].get("name"),
                            "category": api_items[a_idx].get("category"),
                        }
                    )
            continue
        if not levels_clean:
            continue

        if len(db_perk_candidates) == 1:
            d_idx = db_perk_candidates[0]
            doc = db_docs[d_idx]
            if isinstance(doc.get("Value_Key"), dict) or len(levels_clean) == 2:
                consumed_db.add(d_idx)
                matched_items = {}
                for lvl, a_idx in levels_clean.items():
                    consumed_api.add(a_idx)
                    matched_items[lvl] = api_items[a_idx]
                proposed = build_perk_pair_updates(
                    matched_items, vizard_keys, scroll_keys, existing_doc=doc
                )
                record_update(doc, proposed, "perk_pair")
            elif len(levels_clean) == 1:
                # Single scalar Perk doc + single API Perk entry.
                a_idx = next(iter(levels_clean.values()))
                consumed_db.add(d_idx)
                consumed_api.add(a_idx)
                proposed = build_single_updates(
                    api_items[a_idx], vizard_keys, scroll_keys, existing_doc=doc
                )
                record_update(doc, proposed, "name_category")
        elif len(db_perk_candidates) > 1:
            info = {
                "reason": "multiple DB Perks docs share the same name",
                "name": db_docs[db_perk_candidates[0]].get("Item"),
                "db_count": len(db_perk_candidates),
                "api_ids": [api_items[i].get("id") for i in levels_clean.values()],
            }
            ambiguous.append(info)
            logger.warning("Ambiguous DB Perk duplicates for %r", info["name"])
            for d_idx in db_perk_candidates:
                consumed_db.add(d_idx)
            for a_idx in levels_clean.values():
                consumed_api.add(a_idx)
                skipped.append(
                    {
                        "reason": info["reason"],
                        "api_id": api_items[a_idx].get("id"),
                        "name": api_items[a_idx].get("name"),
                        "category": api_items[a_idx].get("category"),
                    }
                )
        else:
            # No DB Perk doc exists yet. Merge only when both Lvl_0 and Lvl_10 exist.
            if "Lvl_0" in levels_clean and "Lvl_10" in levels_clean:
                matched_items = {}
                for lvl, a_idx in levels_clean.items():
                    consumed_api.add(a_idx)
                    matched_items[lvl] = api_items[a_idx]
                display_name = (
                    matched_items.get("Lvl_10", {}).get("name")
                    or matched_items.get("Lvl_0", {}).get("name")
                    or norm_name
                )
                inserts.append(
                    build_new_perk_pair_doc(display_name, matched_items, vizard_keys, scroll_keys)
                )

    # Pass 3: Exact normalized name + category disambiguation against unconsumed DB docs.
    # Unmatched API items stay unconsumed until Pass 4 (slug/alias) and Pass 5 (inserts).
    rem_api_by_name: dict[str, list[int]] = defaultdict(list)
    for a_idx, item in enumerate(api_items):
        if a_idx not in consumed_api:
            rem_api_by_name[normalize_name(item.get("name"))].append(a_idx)

    rem_db_by_name: dict[str, list[int]] = defaultdict(list)
    for d_idx, doc in enumerate(db_docs):
        if d_idx not in consumed_db:
            rem_db_by_name[normalize_name(doc.get("Item"))].append(d_idx)

    for norm_name, a_indices in sorted(rem_api_by_name.items()):
        if not norm_name:
            continue
        d_indices = rem_db_by_name.get(norm_name, [])
        if not d_indices:
            continue

        if len(a_indices) == 1 and len(d_indices) == 1:
            a_idx = a_indices[0]
            d_idx = d_indices[0]
            if _categories_compatible(api_items[a_idx], db_docs[d_idx]):
                consumed_api.add(a_idx)
                consumed_db.add(d_idx)
                proposed = build_single_updates(
                    api_items[a_idx], vizard_keys, scroll_keys, existing_doc=db_docs[d_idx]
                )
                record_update(db_docs[d_idx], proposed, "name")
            else:
                # Incompatible categories (e.g. Aura vs Perk): leave DB doc untouched and
                # let Pass 4 match by slug/alias or Pass 5 insert separately.
                logger.warning(
                    "Category mismatch for %r: API %r (%s) vs DB %r; skipping direct name match",
                    api_items[a_idx].get("name"),
                    api_items[a_idx].get("id"),
                    api_items[a_idx].get("category"),
                    db_docs[d_idx].get("Category"),
                )
            continue

        if len(a_indices) == 1 and len(d_indices) > 1:
            a_idx = a_indices[0]
            api_item = api_items[a_idx]
            mapped_cats = map_api_categories(api_item.get("category"))
            chosen_d_idx: int | None = None
            for cat in mapped_cats:
                cat_matches = [
                    di
                    for di in d_indices
                    if (db_docs[di].get("Category") or "").strip() == cat
                    and _categories_compatible(api_item, db_docs[di])
                ]
                if len(cat_matches) == 1:
                    chosen_d_idx = cat_matches[0]
                    break
                if len(cat_matches) > 1:
                    chosen_d_idx = None
                    break

            if chosen_d_idx is not None:
                consumed_api.add(a_idx)
                consumed_db.add(chosen_d_idx)
                proposed = build_single_updates(
                    api_item, vizard_keys, scroll_keys, existing_doc=db_docs[chosen_d_idx]
                )
                record_update(db_docs[chosen_d_idx], proposed, "name_category_disambiguated")
                other_cats = [
                    db_docs[di].get("Category") for di in d_indices if di != chosen_d_idx
                ]
                logger.info(
                    "Disambiguated duplicate DB item %r: matched Category %r, left untouched: %s",
                    api_item.get("name"),
                    db_docs[chosen_d_idx].get("Category"),
                    other_cats,
                )
                for di in d_indices:
                    if di != chosen_d_idx:
                        skipped.append(
                            {
                                "reason": "secondary duplicate DB doc left untouched",
                                "name": db_docs[di].get("Item"),
                                "category": db_docs[di].get("Category"),
                                "api_id": api_item.get("id"),
                            }
                        )
            else:
                info = {
                    "reason": "ambiguous multiple DB docs with same name",
                    "name": api_item.get("name"),
                    "api_id": api_item.get("id"),
                    "api_category": api_item.get("category"),
                    "db_categories": [db_docs[di].get("Category") for di in d_indices],
                }
                ambiguous.append(info)
                logger.warning("Ambiguous duplicate DB match: %s", info)
                consumed_api.add(a_idx)
                skipped.append(
                    {
                        "reason": info["reason"],
                        "api_id": api_item.get("id"),
                        "name": api_item.get("name"),
                        "category": api_item.get("category"),
                    }
                )
            continue

        # Multiple unconsumed API items and >=1 unconsumed DB docs share the same name.
        available_db = list(d_indices)
        mapped_cat_lists = {
            a_idx: map_api_categories(api_items[a_idx].get("category")) for a_idx in a_indices
        }
        for a_idx in a_indices:
            api_item = api_items[a_idx]
            mapped_cats = mapped_cat_lists[a_idx]

            # Match only when a DB category maps uniquely to this single API item.
            matched_di: int | None = None
            cat_conflict = False
            for cat in mapped_cats:
                cat_matches = [
                    di
                    for di in available_db
                    if (db_docs[di].get("Category") or "").strip() == cat
                    and _categories_compatible(api_item, db_docs[di])
                ]
                if not cat_matches:
                    continue
                competing_api = [
                    other_a for other_a in a_indices if cat in mapped_cat_lists[other_a]
                ]
                if len(competing_api) > 1 or len(cat_matches) > 1:
                    cat_conflict = True
                    break
                matched_di = cat_matches[0]
                break

            if cat_conflict:
                info = {
                    "reason": "multiple API items share name and category",
                    "name": api_item.get("name"),
                    "api_id": api_item.get("id"),
                    "category": api_item.get("category"),
                }
                ambiguous.append(info)
                logger.warning("Ambiguous duplicate API entry: %s", info)
                consumed_api.add(a_idx)
                skipped.append(
                    {
                        "reason": info["reason"],
                        "api_id": api_item.get("id"),
                        "name": api_item.get("name"),
                        "category": api_item.get("category"),
                    }
                )
            elif matched_di is not None:
                available_db.remove(matched_di)
                consumed_api.add(a_idx)
                consumed_db.add(matched_di)
                proposed = build_single_updates(
                    api_item, vizard_keys, scroll_keys, existing_doc=db_docs[matched_di]
                )
                record_update(db_docs[matched_di], proposed, "name_category_disambiguated")
            # Otherwise leave a_idx unconsumed for Pass 4 (slug/alias) or Pass 5 (insert).

    # Pass 4: Known typo aliases and exact slug-id matching on remaining unconsumed docs.
    # Avoids duplicate inserts when the API keeps an item's legacy slug after renaming it.
    rem_db_by_target_id: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for d_idx, doc in enumerate(db_docs):
        if d_idx in consumed_db:
            continue
        norm_name = normalize_name(doc.get("Item"))
        if not norm_name:
            continue
        alias_id = KNOWN_ITEM_ALIASES.get(norm_name)
        if alias_id:
            rem_db_by_target_id[alias_id].append((d_idx, "alias"))
            continue
        slug = slugify_name(doc.get("Item"))
        if slug:
            rem_db_by_target_id[slug].append((d_idx, "slug_id"))

    for target_id, candidates in sorted(rem_db_by_target_id.items()):
        if len(candidates) != 1:
            continue
        d_idx, match_kind = candidates[0]
        a_indices = [i for i in api_by_id.get(target_id, []) if i not in consumed_api]
        if len(a_indices) != 1:
            continue
        a_idx = a_indices[0]
        if not _categories_compatible(api_items[a_idx], db_docs[d_idx]):
            continue
        consumed_db.add(d_idx)
        consumed_api.add(a_idx)
        proposed = build_single_updates(
            api_items[a_idx], vizard_keys, scroll_keys, existing_doc=db_docs[d_idx]
        )
        record_update(db_docs[d_idx], proposed, match_kind)
        logger.info(
            "Matched DB %r to API %r (%s) via %s",
            db_docs[d_idx].get("Item"),
            api_items[a_idx].get("name"),
            target_id,
            match_kind,
        )

    # Pass 5: Insert any remaining unconsumed API items (distinct by name + mapped category).
    ins_api_by_name: dict[str, list[int]] = defaultdict(list)
    for a_idx, item in enumerate(api_items):
        if a_idx not in consumed_api:
            ins_api_by_name[normalize_name(item.get("name"))].append(a_idx)

    for norm_name, a_indices in sorted(ins_api_by_name.items()):
        if not norm_name:
            continue
        if len(a_indices) == 1:
            a_idx = a_indices[0]
            consumed_api.add(a_idx)
            inserts.append(build_new_doc(api_items[a_idx], vizard_keys, scroll_keys))
            continue
        by_cat: dict[str, list[int]] = defaultdict(list)
        for a_idx in a_indices:
            by_cat[map_api_category(api_items[a_idx].get("category"))].append(a_idx)
        for cat, cat_a_indices in by_cat.items():
            if len(cat_a_indices) == 1:
                a_idx = cat_a_indices[0]
                consumed_api.add(a_idx)
                inserts.append(build_new_doc(api_items[a_idx], vizard_keys, scroll_keys))
            else:
                info = {
                    "reason": f"duplicate API items share name and mapped category {cat!r}",
                    "name": api_items[cat_a_indices[0]].get("name"),
                    "api_ids": [api_items[i].get("id") for i in cat_a_indices],
                }
                ambiguous.append(info)
                logger.warning("Ambiguous duplicate API items: %s", info)
                for a_idx in cat_a_indices:
                    consumed_api.add(a_idx)
                    skipped.append(
                        {
                            "reason": info["reason"],
                            "api_id": api_items[a_idx].get("id"),
                            "name": api_items[a_idx].get("name"),
                            "category": api_items[a_idx].get("category"),
                        }
                    )

    missing_names = [
        db_docs[d_idx].get("Item")
        for d_idx in range(len(db_docs))
        if d_idx not in consumed_db
    ]
    updated_fields = sum(1 for u in updates if u["value_changed"])
    updated_sid_only = sum(1 for u in updates if not u["value_changed"])

    summary = {
        "api_total": len(api_items),
        "db_total": len(db_docs),
        "checked": len(api_items),
        "added": len(inserts),
        "updated": len(updates),
        "updated_fields": updated_fields,
        "updated_source_id_only": updated_sid_only,
        "unchanged": len(unchanged),
        "skipped": len(skipped),
        "ambiguous": len(ambiguous),
        "missing_from_api": len(missing_names),
        "vizard_keys": vizard_keys,
        "scroll_keys": scroll_keys,
    }

    return {
        "updates": updates,
        "inserts": inserts,
        "unchanged": unchanged,
        "skipped": skipped,
        "ambiguous": ambiguous,
        "missing_from_api": missing_names,
        "summary": summary,
    }


def _format_diff(diff: dict[str, tuple[Any, Any]]) -> str:
    parts = [f"{k}: {old!r} -> {new!r}" for k, (old, new) in sorted(diff.items())]
    return "; ".join(parts)


def log_plan_summary(plan: dict[str, Any], verbose: bool = False) -> None:
    """Log concise sync plan counts and sample diffs."""
    s = plan["summary"]
    logger.info(
        "Plan summary: api_total=%d db_total=%d added=%d updated=%d "
        "(values=%d, source_id_only=%d) unchanged=%d skipped=%d ambiguous=%d "
        "missing_from_api=%d (rates: vizard_keys=%g scroll_keys=%g)",
        s["api_total"],
        s["db_total"],
        s["added"],
        s["updated"],
        s["updated_fields"],
        s["updated_source_id_only"],
        s["unchanged"],
        s["skipped"],
        s["ambiguous"],
        s["missing_from_api"],
        s["vizard_keys"],
        s["scroll_keys"],
    )

    value_updates = [u for u in plan["updates"] if u["value_changed"]]
    limit = len(value_updates) if verbose else 25
    if value_updates:
        logger.info(
            "Sample value updates (%d of %d):", min(limit, len(value_updates)), len(value_updates)
        )
        for u in value_updates[:limit]:
            logger.info(
                "  [UPDATE] %s (%s, %s): %s",
                u["item"],
                u["category"],
                u["match_kind"],
                _format_diff(u["diff"]),
            )

    inserts = plan["inserts"]
    ins_limit = len(inserts) if verbose else 20
    if inserts:
        logger.info("Sample inserts (%d of %d):", min(ins_limit, len(inserts)), len(inserts))
        for doc in inserts[:ins_limit]:
            logger.info(
                "  [INSERT] %s (%s, rarity=%s, id=%s): VK=%r Demand=%r RoC=%r TaxG=%r TaxGem=%r",
                doc["Item"],
                doc["Category"],
                doc["Rarity"],
                doc.get("source_id"),
                doc["Value_Key"],
                doc["Demand"],
                doc["Rate Of Change"],
                doc["Tax_Gold"],
                doc["Tax_Gem"],
            )

    if verbose and plan["skipped"]:
        logger.info("Skipped entries (%d):", len(plan["skipped"]))
        for item in plan["skipped"]:
            logger.info("  [SKIP] %s", item)

    if verbose and plan["ambiguous"]:
        logger.info("Ambiguous entries (%d):", len(plan["ambiguous"]))
        for item in plan["ambiguous"]:
            logger.info("  [AMBIGUOUS] %s", item)

    if verbose and plan["missing_from_api"]:
        logger.debug(
            "DB items missing from API (kept untouched, %d): %s",
            len(plan["missing_from_api"]),
            sorted(str(n) for n in plan["missing_from_api"]),
        )


def _create_mongo_client(mongo_uri: str, timeout: float) -> Any:
    import pymongo

    timeout_ms = max(1000, int(timeout * 1000))
    kwargs: dict[str, Any] = {
        "serverSelectionTimeoutMS": timeout_ms,
        "connectTimeoutMS": timeout_ms,
        "socketTimeoutMS": timeout_ms,
    }
    try:
        import certifi

        kwargs["tlsCAFile"] = certifi.where()
    except ImportError:
        pass
    return pymongo.MongoClient(mongo_uri, **kwargs)


def apply_sync_plan(
    collection: Any,
    plan: dict[str, Any],
) -> None:
    """Apply inserts and updates to MongoDB value_list without ever deleting documents."""
    from pymongo import InsertOne, UpdateOne
    from pymongo.errors import BulkWriteError

    ops: list[Any] = []
    for u in plan["updates"]:
        ops.append(UpdateOne({"_id": u["doc_id"]}, {"$set": u["set_fields"]}))
    for doc in plan["inserts"]:
        ops.append(InsertOne(doc))

    if not ops:
        logger.info("No document writes needed for %s.%s", DB_NAME, VALUE_LIST_COLLECTION)
        return

    try:
        result = collection.bulk_write(ops, ordered=False)
    except BulkWriteError as exc:
        details = exc.details or {}
        logger.error(
            "MongoDB bulk_write failed: matched=%s modified=%s inserted=%s writeErrors=%d",
            details.get("nMatched"),
            details.get("nModified"),
            details.get("nInserted"),
            len(details.get("writeErrors") or []),
        )
        raise
    logger.info(
        "Applied MongoDB bulk_write: matched=%d modified=%d inserted=%d",
        result.matched_count,
        result.modified_count,
        result.inserted_count,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sync AoT:R item values into MongoDB (silk_bot.value_list)."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read from API and MongoDB and print planned diffs without writing anything.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Run a full sync even if the API fingerprint is unchanged and <24h old.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging and print all diffs/skips.",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Optional path to .env file containing MONGO_URI (default: ./.env next to script).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP and MongoDB timeout in seconds (default: {DEFAULT_TIMEOUT:g}).",
    )
    return parser.parse_args(argv)


def configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)sZ [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    logging.Formatter.converter = time.gmtime
    logging.getLogger("pymongo").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    configure_logging(verbose=args.verbose)

    if not math.isfinite(args.timeout) or args.timeout <= 0:
        logger.error("--timeout must be a finite positive number")
        return 2

    mongo_uri: str | None = None
    client: Any = None
    try:
        mongo_uri = load_mongo_uri(args.env_file)

        logger.info("Fetching AoT:R item data...")
        api_items, meta, source_url = fetch_api_payload(
            timeout=args.timeout,
            retries=DEFAULT_RETRIES,
            backoff=DEFAULT_BACKOFF,
            min_items=DEFAULT_MIN_ITEMS,
        )
        vizard_keys, scroll_keys = extract_meta_rates(meta)
        fingerprint = compute_fingerprint(api_items, meta)
        logger.info(
            "Fetched %d items from %s (meta.updated=%r, latest_history_ts=%r, "
            "vizard_keys=%g, scroll_keys=%g, sha256=%s)",
            len(api_items),
            source_url,
            fingerprint["meta_updated"],
            fingerprint["latest_history_ts"],
            vizard_keys,
            scroll_keys,
            fingerprint["payload_sha256"][:12],
        )

        client = _create_mongo_client(mongo_uri, timeout=args.timeout)
        db = client[DB_NAME]
        value_col = db[VALUE_LIST_COLLECTION]
        meta_col = db[META_COLLECTION]

        prior_state = meta_col.find_one({"_id": META_DOC_ID})
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()

        should_sync, reason = should_run_sync(
            prior_state,
            fingerprint,
            now=now,
            force=args.force,
            max_age_hours=MAX_SYNC_AGE_HOURS,
        )
        if not should_sync:
            logger.info("No update needed (%s); skipping value_list sync.", reason)
            if not args.dry_run:
                meta_col.update_one(
                    {"_id": META_DOC_ID},
                    {
                        "$set": {
                            "last_checked_at": now_iso,
                            "last_status": "skipped",
                            "last_skip_reason": reason,
                        }
                    },
                    upsert=True,
                )
            else:
                logger.info("Dry run: skipped updating %s.%s", DB_NAME, META_COLLECTION)
            return 0

        logger.info("Proceeding with full sync: %s", reason)
        db_docs = list(value_col.find({}))
        plan = build_sync_plan(api_items, db_docs, meta)
        log_plan_summary(plan, verbose=args.verbose)

        if args.dry_run:
            logger.info("Dry run complete: no MongoDB writes were performed.")
            return 0

        apply_sync_plan(value_col, plan)
        meta_col.update_one(
            {"_id": META_DOC_ID},
            {
                "$set": {
                    "last_checked_at": now_iso,
                    "last_full_sync_at": now_iso,
                    "last_status": "synced",
                    "last_sync_reason": reason,
                    "source_url": source_url,
                    "fingerprint": fingerprint,
                    "meta_snapshot": {
                        "vizard_keys": vizard_keys,
                        "scroll_keys": scroll_keys,
                        "updated": fingerprint["meta_updated"],
                    },
                    "last_summary": plan["summary"],
                }
            },
            upsert=True,
        )
        logger.info(
            "Updated sync state in %s.%s (%s)", DB_NAME, META_COLLECTION, META_DOC_ID
        )
        return 0
    except KeyboardInterrupt:
        logger.warning("Interrupted by user")
        return 130
    except Exception as exc:
        logger.error("Auto-update failed: %s", redact_secret(str(exc), mongo_uri))
        if args.verbose:
            logger.debug(
                "Traceback details:\n%s",
                redact_secret(traceback.format_exc(), mongo_uri),
            )
        return 1
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
