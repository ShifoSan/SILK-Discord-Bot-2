"""Unit tests for auto-update.py."""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "auto-update.py"


def load_auto_update_module():
    spec = importlib.util.spec_from_file_location("auto_update", SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load spec for {SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


au = load_auto_update_module()


class FakeBulkResult:
    def __init__(self, matched_count=0, modified_count=0, inserted_count=0):
        self.matched_count = matched_count
        self.modified_count = modified_count
        self.inserted_count = inserted_count


class FakeCollection:
    def __init__(self):
        self.ops = []

    def bulk_write(self, ops, ordered=False):
        self.ops = list(ops)
        return FakeBulkResult(
            matched_count=len(ops),
            modified_count=len(ops),
            inserted_count=0,
        )


def _apply_plan_in_memory(db_docs, plan):
    docs_by_id = {d["_id"]: dict(d) for d in db_docs}
    for u in plan["updates"]:
        docs_by_id[u["doc_id"]].update(u["set_fields"])
    next_id = 10000
    for ins in plan["inserts"]:
        new_doc = dict(ins)
        new_doc["_id"] = f"new-{next_id}"
        next_id += 1
        docs_by_id[new_doc["_id"]] = new_doc
    return list(docs_by_id.values())


class TestTaxParsing(unittest.TestCase):
    def test_empty_and_none(self):
        self.assertEqual(au.parse_tax(None), (None, None))
        self.assertEqual(au.parse_tax(""), (None, None))
        self.assertEqual(au.parse_tax("   "), (None, None))

    def test_gold_and_gem_formats(self):
        self.assertEqual(au.parse_tax("80k gold"), (80000, None))
        self.assertEqual(au.parse_tax("100k Gold"), (100000, None))
        self.assertEqual(au.parse_tax("1,200 Gems"), (None, 1200))
        self.assertEqual(au.parse_tax("5,000 gems"), (None, 5000))
        self.assertEqual(au.parse_tax("1,500 gem"), (None, 1500))
        self.assertEqual(au.parse_tax("58k"), (58000, None))
        self.assertEqual(au.parse_tax("1.2m gold"), (1200000, None))
        self.assertEqual(au.parse_tax("46.4k Gold"), (46400, None))
        self.assertEqual(au.parse_tax("2.5b gold"), (2500000000, None))

    def test_ranges_use_lower_bound(self):
        self.assertEqual(au.parse_tax("384k-768k Gold"), (384000, None))
        self.assertEqual(au.parse_tax_range("384k-768k Gold"), (384000, 768000, "gold"))
        self.assertEqual(au.parse_tax("500k–1m gems"), (None, 500000))
        self.assertEqual(au.parse_tax_range("500k–1m gems"), (500000, 1000000, "gem"))
        self.assertEqual(au.parse_tax("384k - 768k"), (384000, None))

    def test_unparseable_and_invalid_values(self):
        for raw in (
            "N/A",
            "varies",
            "free",
            "-100 gold",
            "abc gems",
            "100 gold extra",
            True,
            False,
            float("nan"),
            float("inf"),
            {},
            [],
        ):
            self.assertEqual(au.parse_tax(raw), (None, None), f"Failed for {raw!r}")

    def test_zero_and_numeric_input(self):
        self.assertEqual(au.parse_tax("0 gold"), (0, None))
        self.assertEqual(au.parse_tax(46000), (46000, None))
        self.assertEqual(au.parse_tax(46000.5), (46000.5, None))

    def test_preserves_existing_tax_when_missing_or_unparseable(self):
        existing_gold = {"Tax_Gold": 58000, "Tax_Gem": None}
        existing_gem = {"Tax_Gold": None, "Tax_Gem": 5625}
        for bad_tax in (None, "", "TBD"):
            updates_g = au.build_single_updates(
                {"id": "a", "name": "A", "value": 10, "tax": bad_tax},
                900.0,
                2.5,
                existing_doc=existing_gold,
            )
            self.assertEqual((updates_g["Tax_Gold"], updates_g["Tax_Gem"]), (58000, None))
            updates_gem = au.build_single_updates(
                {"id": "b", "name": "B", "value": 10, "tax": bad_tax},
                900.0,
                2.5,
                existing_doc=existing_gem,
            )
            self.assertEqual((updates_gem["Tax_Gold"], updates_gem["Tax_Gem"]), (None, 5625))

    def test_preserves_artifact_min_max_tax_dict(self):
        existing = {
            "Category": "Artifact",
            "Rarity": "Mythic",
            "Tax_Gold": {"Min": 480000, "Max": 960000},
            "Tax_Gem": None,
        }
        updates = au.build_single_updates(
            {"id": "colossal-scars", "name": "Colossal Scars", "value": 30, "tax": "384k-768k Gold"},
            900.0,
            2.5,
            existing_doc=existing,
        )
        self.assertEqual(updates["Tax_Gold"], {"Min": 384000, "Max": 768000})
        self.assertIsNone(updates["Tax_Gem"])


class TestRateOfChange(unittest.TestCase):
    def test_non_stable_trend_title_cased(self):
        self.assertEqual(au.derive_rate_of_change("rising", 10, 10), "Rising")
        self.assertEqual(au.derive_rate_of_change("dropping", 10, 10), "Dropping")
        self.assertEqual(au.derive_rate_of_change("overpaid", 10, 20), "Overpaid")
        self.assertEqual(au.derive_rate_of_change("  high demand ", 10, 10), "High Demand")

    def test_stable_derives_from_value_vs_prev(self):
        self.assertEqual(au.derive_rate_of_change("stable", 120, 100), "Rising")
        self.assertEqual(au.derive_rate_of_change("Stable", 80, 100), "Dropping")
        self.assertEqual(au.derive_rate_of_change("stable", 100, 100), "Stable")
        self.assertEqual(au.derive_rate_of_change("stable", 100, None), "Stable")
        self.assertEqual(au.derive_rate_of_change("stable", None, 100), "Stable")
        self.assertEqual(au.derive_rate_of_change("stable", 120, 100, na=True), "Stable")
        self.assertEqual(au.derive_rate_of_change(None, 120, 100), "Rising")


class TestDerivedValues(unittest.TestCase):
    def test_default_and_custom_meta_rates(self):
        self.assertEqual(au.compute_derived_values(900, 900.0, 2.5), (900, 1, 360))
        self.assertEqual(au.compute_derived_values(20, 900.0, 2.5), (20, 0.022222, 8))
        viz, scroll = au.extract_meta_rates({"vizard_keys": 1000, "scroll_keys": 4})
        self.assertEqual((viz, scroll), (1000.0, 4.0))
        self.assertEqual(au.compute_derived_values(500, viz, scroll), (500, 0.5, 125))

    def test_zero_negative_and_missing_rate_guards(self):
        self.assertEqual(au.compute_derived_values(100, 0, 0), (100, None, None))
        self.assertEqual(au.compute_derived_values(100, -5, None), (100, None, None))
        self.assertEqual(
            au.extract_meta_rates({"vizard_keys": 0, "scroll_keys": -1}),
            (au.DEFAULT_VIZARD_KEYS, au.DEFAULT_SCROLL_KEYS),
        )

    def test_none_na_and_invalid_values(self):
        self.assertEqual(au.compute_derived_values(None, 900.0, 2.5), (None, None, None))
        self.assertEqual(au.compute_derived_values(100, 900.0, 2.5, na=True), (None, None, None))
        self.assertEqual(au.compute_derived_values(True, 900.0, 2.5), (None, None, None))
        self.assertEqual(au.compute_derived_values(float("nan"), 900.0, 2.5), (None, None, None))
        self.assertEqual(au.compute_derived_values("100", 900.0, 2.5), (None, None, None))


class TestCategoryAndRarityMapping(unittest.TestCase):
    def test_category_mapping_and_multi_category(self):
        self.assertEqual(au.map_api_category("Anime Crates"), "Cosmetics")
        self.assertEqual(au.map_api_category("Blade Burst"), "Cosmetics")
        self.assertEqual(au.map_api_category("Gamepasses"), "Robux Items")
        self.assertEqual(au.map_api_category("Market"), "Shop")
        self.assertEqual(au.map_api_category("Artifacts"), "Artifact")
        self.assertEqual(au.map_api_category("Perks"), "Perks")
        self.assertEqual(au.map_api_category("Family"), "Family")
        self.assertEqual(au.map_api_category("Leaderboard"), "Leaderboard")
        self.assertEqual(au.map_api_category("Waves"), "Cosmetics")
        self.assertEqual(au.map_api_category("Shifting"), "Raid & Mission Drops")
        self.assertEqual(au.map_api_category("Unmapped Future Cat"), "Cosmetics")
        self.assertEqual(
            au.map_api_categories("Raid Drops, Market, Shifting"),
            ["Raid & Mission Drops", "Shop"],
        )
        self.assertEqual(
            au.map_api_category("Market, Artifacts"),
            "Artifact",
        )

    def test_divine_rarity_preserved_on_new_items(self):
        doc = au.build_new_doc(
            {
                "id": "godforged",
                "name": "Godforged",
                "category": "Perks",
                "rarity": "Divine",
                "demand": 10,
                "value": 90,
                "prev": 100,
                "trend": "stable",
                "tax": "1.2m Gold",
            },
            900.0,
            2.5,
        )
        self.assertEqual(doc["Category"], "Perks")
        self.assertEqual(doc["Rarity"], "Divine")
        self.assertEqual(doc["Rate Of Change"], "Dropping")
        self.assertEqual(doc["Tax_Gold"], 1200000)

    def test_preserves_existing_db_category_and_rarity_on_matched_item(self):
        db_docs = [
            {
                "_id": "id1",
                "Item": "Some Item",
                "Category": "Shop",
                "Rarity": "Events",
                "Demand": 5,
                "Value_Key": 10,
                "Value_Viz": 0.011111,
                "Value_Scroll": 4,
                "Rate Of Change": "Stable",
                "Tax_Gold": 50000,
                "Tax_Gem": None,
            }
        ]
        api_items = [
            {
                "id": "some-item",
                "name": "Some Item",
                "category": "Anime Crates",
                "rarity": "Divine",
                "demand": 7,
                "value": 20,
                "prev": 10,
                "trend": "stable",
                "tax": "80k Gold",
            }
        ]
        plan = au.build_sync_plan(api_items, db_docs, {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(len(plan["updates"]), 1)
        set_fields = plan["updates"][0]["set_fields"]
        self.assertNotIn("Category", set_fields)
        self.assertNotIn("Rarity", set_fields)
        self.assertEqual(set_fields["Value_Key"], 20)
        self.assertEqual(set_fields["Rate Of Change"], "Rising")

    def test_fills_missing_category_and_rarity_when_db_none(self):
        existing = {"Category": None, "Rarity": None, "Tax_Gold": None, "Tax_Gem": None}
        updates = au.build_single_updates(
            {
                "id": "x",
                "name": "X",
                "category": "Market",
                "rarity": "Divine",
                "value": 10,
                "tax": "10k Gold",
            },
            900.0,
            2.5,
            existing_doc=existing,
        )
        self.assertEqual(updates["Category"], "Shop")
        self.assertEqual(updates["Rarity"], "Divine")


class TestDuplicateDisambiguation(unittest.TestCase):
    def test_black_flash_perk_pair_vs_aura_no_collision(self):
        db_docs = [
            {
                "_id": "perk-bf",
                "Item": "Black Flash",
                "Category": "Perks",
                "Rarity": "Mythic",
                "Demand": 8,
                "Value_Key": {"Lvl_0": 20, "Lvl_10": 35},
                "Value_Viz": {"Lvl_0": 0.022222, "Lvl_10": 0.038889},
                "Value_Scroll": {"Lvl_0": 7, "Lvl_10": 12},
                "Rate Of Change": "Stable",
                "Tax_Gold": {"Lvl_0": 480000, "Lvl_10": 960000},
                "Tax_Gem": None,
                "image_link": "https://example.com/bf_perk.webp",
            },
            {
                "_id": "aura-bf",
                "Item": "Black Flash Aura",
                "Category": "Cosmetics",
                "Rarity": "Legendary",
                "Demand": 3,
                "Value_Key": 15300,
                "Value_Viz": 17,
                "Value_Scroll": 5100,
                "Rate Of Change": "Dropping",
                "Tax_Gold": None,
                "Tax_Gem": 5625,
                "image_link": "https://example.com/bf_aura.webp",
            },
        ]
        api_items = [
            {
                "id": "black-flash-aura",
                "name": "Black Flash",
                "category": "Anime Crates",
                "subcat": "JJK Crate",
                "rarity": "Legendary",
                "demand": 6,
                "value": 10800,
                "prev": 11700,
                "trend": "stable",
                "tax": "5,000 gems",
            },
            {
                "id": "black-flash",
                "name": "Black Flash",
                "category": "Perks",
                "subcat": "Perk +10",
                "rarity": "Mythic",
                "demand": 8,
                "value": 35,
                "prev": 35,
                "trend": "stable",
                "tax": "768k Gold",
            },
            {
                "id": "black-flash-2",
                "name": "Black Flash",
                "category": "Perks",
                "subcat": "Perk +0",
                "rarity": "Mythic",
                "demand": 8,
                "value": 20,
                "prev": 20,
                "trend": "stable",
                "tax": "384k gold",
            },
        ]
        plan = au.build_sync_plan(api_items, db_docs, {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(plan["summary"]["ambiguous"], 0)
        self.assertEqual(len(plan["updates"]), 2)
        self.assertEqual(len(plan["inserts"]), 0)
        self.assertEqual(plan["missing_from_api"], [])

        by_doc = {u["doc_id"]: u for u in plan["updates"]}
        perk_upd = by_doc["perk-bf"]
        self.assertEqual(perk_upd["match_kind"], "perk_pair")
        self.assertEqual(
            perk_upd["set_fields"]["source_id"],
            {"Lvl_0": "black-flash-2", "Lvl_10": "black-flash"},
        )
        self.assertEqual(
            perk_upd["set_fields"]["Tax_Gold"],
            {"Lvl_0": 384000, "Lvl_10": 768000},
        )
        aura_upd = by_doc["aura-bf"]
        self.assertEqual(aura_upd["match_kind"], "slug_id")
        self.assertEqual(aura_upd["set_fields"]["source_id"], "black-flash-aura")
        self.assertEqual(aura_upd["set_fields"]["Value_Key"], 10800)
        self.assertNotIn("Category", aura_upd["set_fields"])
        self.assertNotIn("image_link", aura_upd["set_fields"])

    def test_shard_shop_vs_raid_mission_drops_disambiguation(self):
        db_docs = [
            {
                "_id": "s-raid",
                "Item": "Colossal Shard",
                "Category": "Raid & Mission Drops",
                "Rarity": "Legendary",
                "Demand": 6,
                "Value_Key": 10,
                "Value_Viz": 0.011111,
                "Value_Scroll": 3,
                "Rate Of Change": "Dropping",
                "Tax_Gold": 58000,
                "Tax_Gem": None,
            },
            {
                "_id": "s-shop",
                "Item": "Colossal Shard",
                "Category": "Shop",
                "Rarity": "Legendary",
                "Demand": 5,
                "Value_Key": 9,
                "Value_Viz": 0.01,
                "Value_Scroll": 3,
                "Rate Of Change": "Stable",
                "Tax_Gold": 58000,
                "Tax_Gem": None,
            },
        ]
        api_items = [
            {
                "id": "colossal-shard",
                "name": "Colossal Shard",
                "category": "Raid Drops, Market, Shifting",
                "rarity": "Legendary",
                "demand": 8,
                "value": 9,
                "prev": 9,
                "trend": "stable",
                "tax": "46k Gold",
            }
        ]
        plan = au.build_sync_plan(api_items, db_docs, {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(plan["summary"]["ambiguous"], 0)
        self.assertEqual(len(plan["updates"]), 1)
        self.assertEqual(plan["updates"][0]["doc_id"], "s-raid")
        self.assertEqual(plan["updates"][0]["match_kind"], "name_category_disambiguated")
        self.assertEqual(len(plan["skipped"]), 1)
        self.assertEqual(plan["skipped"][0]["category"], "Shop")
        self.assertEqual(plan["missing_from_api"], ["Colossal Shard"])

    def test_new_perk_pair_merges_into_single_doc(self):
        api_items = [
            {
                "id": "other-legendary-perks",
                "name": "Other Legendary Perks",
                "category": "Perks",
                "subcat": "Perk +10",
                "rarity": "Legendary",
                "demand": 2,
                "value": 5,
                "prev": 5,
                "trend": "stable",
                "tax": "224k Gold",
            },
            {
                "id": "other-legendary-perks-2",
                "name": "Other Legendary Perks",
                "category": "Perks",
                "subcat": "Perk +0",
                "rarity": "Legendary",
                "demand": 2,
                "value": 2,
                "prev": 2,
                "trend": "stable",
                "tax": "112k Gold",
            },
        ]
        plan = au.build_sync_plan(api_items, [], {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(len(plan["inserts"]), 1)
        doc = plan["inserts"][0]
        self.assertEqual(doc["Value_Key"], {"Lvl_0": 2, "Lvl_10": 5})
        self.assertEqual(doc["Tax_Gold"], {"Lvl_0": 112000, "Lvl_10": 224000})
        self.assertEqual(
            doc["source_id"],
            {"Lvl_0": "other-legendary-perks-2", "Lvl_10": "other-legendary-perks"},
        )

    def test_deterministic_source_id_matching_handles_renamed_items_and_perks(self):
        db_docs = [
            {
                "_id": "doc-single",
                "Item": "Legacy Aura Name",
                "Category": "Cosmetics",
                "Rarity": "Legendary",
                "Demand": 5,
                "Value_Key": 1000,
                "Value_Viz": 1.111111,
                "Value_Scroll": 400,
                "Rate Of Change": "Stable",
                "Tax_Gold": None,
                "Tax_Gem": 5000,
                "source_id": "aura-xyz",
            },
            {
                "_id": "doc-perk",
                "Item": "Old Perk Label",
                "Category": "Perks",
                "Rarity": "Mythic",
                "Demand": 7,
                "Value_Key": {"Lvl_0": 10, "Lvl_10": 20},
                "Value_Viz": {"Lvl_0": 0.011111, "Lvl_10": 0.022222},
                "Value_Scroll": {"Lvl_0": 4, "Lvl_10": 8},
                "Rate Of Change": "Stable",
                "Tax_Gold": {"Lvl_0": 384000, "Lvl_10": 768000},
                "Tax_Gem": None,
                "source_id": {"Lvl_0": "perk-xyz-0", "Lvl_10": "perk-xyz-10"},
            },
        ]
        api_items = [
            {
                "id": "aura-xyz",
                "name": "Renamed Aura",
                "category": "Anime Crates",
                "rarity": "Legendary",
                "demand": 6,
                "value": 1800,
                "prev": 1000,
                "trend": "stable",
                "tax": "5,000 gems",
            },
            {
                "id": "perk-xyz-0",
                "name": "Renamed Perk",
                "category": "Perks",
                "subcat": "Perk +0",
                "rarity": "Mythic",
                "demand": 8,
                "value": 12,
                "prev": 10,
                "trend": "stable",
                "tax": "384k Gold",
            },
            {
                "id": "perk-xyz-10",
                "name": "Renamed Perk",
                "category": "Perks",
                "subcat": "Perk +10",
                "rarity": "Mythic",
                "demand": 8,
                "value": 25,
                "prev": 20,
                "trend": "stable",
                "tax": "768k Gold",
            },
        ]
        plan = au.build_sync_plan(api_items, db_docs, {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(plan["summary"]["added"], 0)
        self.assertEqual(plan["summary"]["updated"], 2)
        by_id = {u["doc_id"]: u for u in plan["updates"]}
        self.assertEqual(by_id["doc-single"]["match_kind"], "source_id")
        self.assertEqual(by_id["doc-single"]["set_fields"]["Value_Key"], 1800)
        self.assertNotIn("Item", by_id["doc-single"]["set_fields"])
        self.assertEqual(by_id["doc-perk"]["match_kind"], "source_id_perk_pair")
        self.assertEqual(by_id["doc-perk"]["set_fields"]["Value_Key"], {"Lvl_0": 12, "Lvl_10": 25})

    def test_ambiguous_duplicate_api_items_same_category_skipped(self):
        api_items = [
            {"id": "dup-1", "name": "Mystery", "category": "Market", "value": 10},
            {"id": "dup-2", "name": "Mystery", "category": "Market", "value": 20},
        ]
        plan = au.build_sync_plan(api_items, [], {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(len(plan["inserts"]), 0)
        self.assertEqual(len(plan["ambiguous"]), 1)
        self.assertEqual(len(plan["skipped"]), 2)


class TestChangeDetection(unittest.TestCase):
    def setUp(self):
        self.base_items = [
            {
                "id": "item-1",
                "name": "Item 1",
                "category": "Market",
                "subcat": "",
                "rarity": "Rare",
                "demand": 5,
                "value": 100,
                "prev": 100,
                "trend": "stable",
                "tax": "50k Gold",
                "value_history": [{"t": "2026-12-20T00:00:00+00:00", "v": 100}],
            }
        ]
        self.base_meta = {"vizard_keys": 900.0, "scroll_keys": 2.5, "updated": "Dec 26"}
        self.base_fp = au.compute_fingerprint(self.base_items, self.base_meta)
        self.now = datetime(2026, 12, 26, 18, 0, 0, tzinfo=timezone.utc)
        self.prior_state = {
            "_id": au.META_DOC_ID,
            "fingerprint": self.base_fp,
            "last_full_sync_at": (self.now - timedelta(hours=2)).isoformat(),
        }

    def test_unchanged_skips(self):
        run, reason = au.should_run_sync(self.prior_state, self.base_fp, now=self.now)
        self.assertFalse(run)
        self.assertEqual(reason, "up to date")

    def test_numeric_float_int_and_order_invariant(self):
        items_reordered = [
            {
                **self.base_items[0],
                "value": 100.0,
                "prev": 100.0,
                "value_history": [{"t": "2026-12-20T00:00:00+00:00", "v": 100.0}],
            }
        ]
        fp2 = au.compute_fingerprint(items_reordered, self.base_meta)
        self.assertEqual(self.base_fp, fp2)

    def test_value_history_timestamp_changed_syncs(self):
        changed_items = [
            {
                **self.base_items[0],
                "value_history": [
                    {"t": "2026-12-20T00:00:00+00:00", "v": 100},
                    {"t": "2026-12-26T12:00:00+00:00", "v": 100},
                ],
            }
        ]
        fp = au.compute_fingerprint(changed_items, self.base_meta)
        run, reason = au.should_run_sync(self.prior_state, fp, now=self.now)
        self.assertTrue(run)
        self.assertIn("value_history", reason)

    def test_meta_updated_changed_syncs(self):
        fp = au.compute_fingerprint(self.base_items, {**self.base_meta, "updated": "Dec 27"})
        run, reason = au.should_run_sync(self.prior_state, fp, now=self.now)
        self.assertTrue(run)
        self.assertIn("meta.updated", reason)

    def test_24h_elapsed_syncs(self):
        old_state = {
            **self.prior_state,
            "last_full_sync_at": (self.now - timedelta(hours=24)).isoformat(),
        }
        run, reason = au.should_run_sync(old_state, self.base_fp, now=self.now)
        self.assertTrue(run)
        self.assertIn("24h", reason)

    def test_force_and_no_prior_state_sync(self):
        run_force, reason_force = au.should_run_sync(
            self.prior_state, self.base_fp, now=self.now, force=True
        )
        self.assertTrue(run_force)
        self.assertIn("--force", reason_force)

        run_none, reason_none = au.should_run_sync(None, self.base_fp, now=self.now)
        self.assertTrue(run_none)
        self.assertIn("no prior sync state", reason_none)


class TestSyncPlanSafetyAndHelpers(unittest.TestCase):
    def test_preserves_image_link_and_extra_fields_and_never_deletes(self):
        db_docs = [
            {
                "_id": "keep-1",
                "Item": "Alpha",
                "Category": "Cosmetics",
                "Rarity": "Epic",
                "Demand": 4,
                "Value_Key": 500,
                "Value_Viz": 0.555556,
                "Value_Scroll": 200,
                "Rate Of Change": "Stable",
                "Tax_Gold": None,
                "Tax_Gem": 1200,
                "image_link": "https://res.cloudinary.com/example/alpha.webp",
                "custom_note": "keep me",
            },
            {
                "_id": "missing-1",
                "Item": "Retired Item",
                "Category": "Cosmetics",
                "Rarity": "Events",
                "Demand": 1,
                "Value_Key": 999,
                "Value_Viz": 1.11,
                "Value_Scroll": 399.6,
                "Rate Of Change": "Stable",
                "Tax_Gold": 10000,
                "Tax_Gem": None,
                "image_link": "https://res.cloudinary.com/example/retired.webp",
            },
        ]
        api_items = [
            {
                "id": "alpha",
                "name": "Alpha",
                "category": "Anime Crates",
                "rarity": "Epic",
                "demand": 6,
                "value": 900,
                "prev": 500,
                "trend": "stable",
                "tax": "unparseable tax",
                "img": "alpha_filename_only.png",
            }
        ]
        plan = au.build_sync_plan(api_items, db_docs, {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(len(plan["updates"]), 1)
        set_fields = plan["updates"][0]["set_fields"]
        self.assertNotIn("image_link", set_fields)
        self.assertNotIn("custom_note", set_fields)
        self.assertNotIn("Tax_Gem", set_fields)
        self.assertNotIn("Tax_Gold", set_fields)
        self.assertEqual(plan["missing_from_api"], ["Retired Item"])

        fake_col = FakeCollection()
        au.apply_sync_plan(fake_col, plan)
        self.assertEqual(len(fake_col.ops), 1)
        self.assertEqual(type(fake_col.ops[0]).__name__, "UpdateOne")

        # Second pass after applying in memory should be fully idempotent.
        updated_docs = _apply_plan_in_memory(db_docs, plan)
        alpha_after = next(d for d in updated_docs if d["_id"] == "keep-1")
        self.assertEqual(alpha_after["image_link"], "https://res.cloudinary.com/example/alpha.webp")
        self.assertEqual(alpha_after["custom_note"], "keep me")
        self.assertEqual(alpha_after["Tax_Gem"], 1200)
        plan2 = au.build_sync_plan(api_items, updated_docs, {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(plan2["summary"]["added"], 0)
        self.assertEqual(plan2["summary"]["updated"], 0)
        self.assertEqual(plan2["summary"]["ambiguous"], 0)

    def test_redact_secret_and_env_loading(self):
        secret = "mongodb+srv://alice:s3cr3tp4ss@cluster.example.net/silk_bot"
        msg = f"Failed to connect to {secret} (user alice:s3cr3tp4ss, pwd s3cr3tp4ss)"
        redacted = au.redact_secret(msg, secret)
        self.assertNotIn("s3cr3tp4ss", redacted)
        self.assertNotIn("alice:s3cr3tp4ss", redacted)
        self.assertNotIn(secret, redacted)

        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                '# comment\nexport MONGO_URI="mongodb+srv://u:p@h/db"\nOTHER=1 # trailing\n',
                encoding="utf-8",
            )
            parsed = au.parse_env_file(env_path)
            self.assertEqual(parsed["MONGO_URI"], "mongodb+srv://u:p@h/db")
            self.assertEqual(parsed["OTHER"], "1")
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(au.load_mongo_uri(env_path), "mongodb+srv://u:p@h/db")
            with mock.patch.dict(os.environ, {"MONGO_URI": "mongodb://override"}, clear=True):
                self.assertEqual(au.load_mongo_uri(env_path), "mongodb://override")


class TestRecheckRegressionFixes(unittest.TestCase):
    def test_owners_choice_treated_as_unpriced(self):
        # Pure helper check
        self.assertEqual(
            au.compute_derived_values(9000000, 900, 2.5, oc=True),
            (None, None, None),
        )
        db_docs = [
            {
                "_id": "lb-1",
                "Item": "Monarch's Aura",
                "Category": "Leaderboard",
                "Rarity": "Mythic",
                "Demand": "UNKNOWN",
                "Value_Key": None,
                "Value_Viz": None,
                "Value_Scroll": None,
                "Rate Of Change": "Stable",
                "Tax_Gold": None,
                "Tax_Gem": 100000,
            }
        ]
        api_items = [
            {
                "id": "monarch-s-aura",
                "name": "Monarch's Aura",
                "category": "Leaderboard",
                "rarity": "Divine",
                "demand": 0,
                "value": 9000000.0,
                "prev": 0.0,
                "trend": "stable",
                "tax": "80k Gems",
                "oc": True,
                "na": False,
            },
            {
                "id": "collapse",
                "name": "Collapse",
                "category": "Leaderboard",
                "rarity": "Divine",
                "demand": 0,
                "value": 0.0,
                "prev": 0.0,
                "trend": "stable",
                "tax": None,
                "oc": True,
                "na": False,
            },
        ]
        plan = au.build_sync_plan(api_items, db_docs, {"vizard_keys": 900, "scroll_keys": 2.5})
        upd = plan["updates"][0]["set_fields"]
        self.assertNotIn("Value_Key", upd)
        self.assertNotIn("Value_Viz", upd)
        self.assertNotIn("Value_Scroll", upd)
        self.assertNotIn("Demand", upd)
        self.assertNotIn("Rate Of Change", upd)
        self.assertEqual(upd["Tax_Gem"], 80000)
        self.assertEqual(upd["source_id"], "monarch-s-aura")

        ins = plan["inserts"][0]
        self.assertIsNone(ins["Value_Key"])
        self.assertIsNone(ins["Value_Viz"])
        self.assertIsNone(ins["Value_Scroll"])
        self.assertIsNone(ins["Demand"])
        self.assertEqual(ins["Rate Of Change"], "Stable")

    def test_preserves_overpriced_and_unstable_when_api_trend_stable(self):
        self.assertEqual(
            au.derive_rate_of_change("stable", 100, 200, existing_rate="Overpriced"),
            "Overpriced",
        )
        self.assertEqual(
            au.derive_rate_of_change("stable", 200, 100, existing_rate="Unstable"),
            "Unstable",
        )
        # Explicit non-stable API trend still overrides preserved label.
        self.assertEqual(
            au.derive_rate_of_change("dropping", 100, 200, existing_rate="Overpriced"),
            "Dropping",
        )
        # Normal Stable/Rising/Dropping still derive from value vs prev.
        self.assertEqual(
            au.derive_rate_of_change("stable", 200, 100, existing_rate="Dropping"),
            "Rising",
        )

    def test_slug_and_alias_matching_avoids_duplicate_inserts(self):
        db_docs = [
            {
                "_id": "d-exp",
                "Item": "Exp Potion 2h",
                "Category": "Shop",
                "Rarity": "Legendary",
                "Demand": 2,
                "Value_Key": 5,
                "Value_Viz": 0.005556,
                "Value_Scroll": 2,
                "Rate Of Change": "Stable",
                "Tax_Gold": 46400,
                "Tax_Gem": None,
            },
            {
                "_id": "d-mil",
                "Item": "Miliary Attire",
                "Category": "Cosmetics",
                "Rarity": "Rare",
                "Demand": 3,
                "Value_Key": 10,
                "Value_Viz": 0.011111,
                "Value_Scroll": 4,
                "Rate Of Change": "Stable",
                "Tax_Gold": 24000,
                "Tax_Gem": None,
                "image_link": "https://res.cloudinary.com/example/mil.webp",
            },
            {
                "_id": "d-sus",
                "Item": "Susanno's Wings",
                "Category": "Cosmetics",
                "Rarity": "Legendary",
                "Demand": 6,
                "Value_Key": 150,
                "Value_Viz": 0.166667,
                "Value_Scroll": 60,
                "Rate Of Change": "Stable",
                "Tax_Gold": None,
                "Tax_Gem": 4500,
                "image_link": "https://res.cloudinary.com/example/sus.webp",
            },
        ]
        api_items = [
            {
                "id": "exp-potion-2h",
                "name": "2x XP Boost [2h]",
                "category": "Market",
                "rarity": "Legendary",
                "demand": 4,
                "value": 10,
                "prev": 10,
                "trend": "stable",
                "tax": "46.4k Gold",
            },
            {
                "id": "military-attire",
                "name": "Military Attire",
                "category": "Scout Fashion",
                "rarity": "Rare",
                "demand": 4,
                "value": 20,
                "prev": 20,
                "trend": "stable",
                "tax": "24k Gold",
            },
            {
                "id": "susanoo-s-wings",
                "name": "Susanoo's Wings",
                "category": "Anime Crates",
                "rarity": "Legendary",
                "demand": 7,
                "value": 180,
                "prev": 180,
                "trend": "stable",
                "tax": "4,500 Gems",
            },
        ]
        plan = au.build_sync_plan(api_items, db_docs, {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(len(plan["inserts"]), 0)
        self.assertEqual(len(plan["updates"]), 3)
        self.assertEqual(plan["missing_from_api"], [])
        by_doc = {u["doc_id"]: u for u in plan["updates"]}
        self.assertEqual(by_doc["d-exp"]["match_kind"], "slug_id")
        self.assertEqual(by_doc["d-mil"]["match_kind"], "alias")
        self.assertEqual(by_doc["d-sus"]["match_kind"], "alias")
        for u in plan["updates"]:
            self.assertNotIn("Item", u["set_fields"])
            self.assertNotIn("image_link", u["set_fields"])

    def test_perk_cross_unit_tax_flip_clears_stale_level(self):
        existing_doc = {
            "_id": "p1",
            "Item": "Sample Perk",
            "Category": "Perks",
            "Rarity": "Mythic",
            "Demand": 5,
            "Value_Key": {"Lvl_0": 10, "Lvl_10": 20},
            "Value_Viz": {"Lvl_0": 0.011111, "Lvl_10": 0.022222},
            "Value_Scroll": {"Lvl_0": 4, "Lvl_10": 8},
            "Rate Of Change": "Overpriced",
            "Tax_Gold": {"Lvl_0": 384000, "Lvl_10": 768000},
            "Tax_Gem": None,
        }
        levels = {
            "Lvl_0": {"id": "sp-0", "value": 10, "prev": 10, "trend": "stable", "demand": 5, "tax": "100 Gems"},
            "Lvl_10": {"id": "sp-10", "value": 20, "prev": 20, "trend": "stable", "demand": 5, "tax": "768k Gold"},
        }
        upd = au.build_perk_pair_updates(levels, 900, 2.5, existing_doc=existing_doc)
        self.assertEqual(upd["Tax_Gold"], {"Lvl_10": 768000})
        self.assertEqual(upd["Tax_Gem"], {"Lvl_0": 100})
        self.assertEqual(upd["Rate Of Change"], "Overpriced")

        # Both levels flipping to Gems clears Tax_Gold to None.
        levels_all_gem = {
            "Lvl_0": {"id": "sp-0", "value": 10, "prev": 10, "trend": "stable", "demand": 5, "tax": "100 Gems"},
            "Lvl_10": {"id": "sp-10", "value": 20, "prev": 20, "trend": "stable", "demand": 5, "tax": "200 Gems"},
        }
        upd2 = au.build_perk_pair_updates(levels_all_gem, 900, 2.5, existing_doc=existing_doc)
        self.assertIsNone(upd2["Tax_Gold"])
        self.assertEqual(upd2["Tax_Gem"], {"Lvl_0": 100, "Lvl_10": 200})

    def test_pass2_perk_conflict_does_not_double_log_in_later_passes(self):
        db_docs = [
            {
                "_id": "p-dup",
                "Item": "Clash Perk",
                "Category": "Perks",
                "Rarity": "Mythic",
                "Value_Key": {"Lvl_0": 10, "Lvl_10": 20},
            }
        ]
        api_items = [
            {"id": "cp-a", "name": "Clash Perk", "category": "Perks", "subcat": "Perk +10", "value": 20},
            {"id": "cp-b", "name": "Clash Perk", "category": "Perks", "subcat": "Perk +10", "value": 25},
            {"id": "cp-0", "name": "Clash Perk", "category": "Perks", "subcat": "Perk +0", "value": 10},
        ]
        plan = au.build_sync_plan(api_items, db_docs, {"vizard_keys": 900, "scroll_keys": 2.5})
        self.assertEqual(len(plan["ambiguous"]), 1)
        self.assertEqual(len(plan["updates"]), 0)
        self.assertEqual(len(plan["inserts"]), 0)
        self.assertEqual(len(plan["skipped"]), 3)

    def test_fingerprint_normalizes_meta_rates_and_demand_types(self):
        items_int = [{"id": "a", "name": "A", "value": 10, "prev": 10, "demand": 5}]
        items_flt = [{"id": "a", "name": "A", "value": 10.0, "prev": 10.0, "demand": 5.0}]
        fp1 = au.compute_fingerprint(items_int, {"vizard_keys": 900, "scroll_keys": 2.5})
        fp2 = au.compute_fingerprint(items_flt, {"vizard_keys": 900.0, "scroll_keys": 2.5})
        self.assertEqual(fp1["payload_sha256"], fp2["payload_sha256"])

    def test_main_rejects_non_finite_timeout(self):
        self.assertEqual(au.main(["--timeout", "nan"]), 2)
        self.assertEqual(au.main(["--timeout", "inf"]), 2)
        self.assertEqual(au.main(["--timeout", "-1"]), 2)

    def test_create_mongo_client_uses_certifi_ca_bundle(self):
        fake_pymongo = mock.MagicMock()
        fake_certifi = mock.MagicMock()
        fake_certifi.where.return_value = "/mock/cacert.pem"
        with mock.patch.dict(sys.modules, {"pymongo": fake_pymongo, "certifi": fake_certifi}):
            au._create_mongo_client("mongodb+srv://user:pass@cluster.example.net/", timeout=15.0)
        fake_pymongo.MongoClient.assert_called_once_with(
            "mongodb+srv://user:pass@cluster.example.net/",
            serverSelectionTimeoutMS=15000,
            connectTimeoutMS=15000,
            socketTimeoutMS=15000,
            tlsCAFile="/mock/cacert.pem",
        )


if __name__ == "__main__":
    unittest.main()
