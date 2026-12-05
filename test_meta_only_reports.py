import os
os.environ.setdefault("META_AD_ACCOUNT_ID", "act_1")
import unittest
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo
from unittest.mock import patch
from bot import report

def dt(s): return datetime.fromisoformat(s)

class MetaOnlyTests(unittest.TestCase):
    @patch.object(report.meta, "_get", return_value={"currency": "USD", "timezone_name": "America/New_York"})
    @patch.object(report.meta, "spend", return_value=10)
    def test_total_is_meta_only_and_tiktok_not_called(self, *m):
        start = dt("2026-11-13T00:00:00-05:00"); now = dt("2026-11-13T13:38:00-05:00")
        with patch.object(report.tiktok, "spend", side_effect=AssertionError("tiktok must not be read")):
            ad = report._ad_totals(start, now, now)
        self.assertEqual(ad["total"], 10); self.assertEqual(ad["note"], "")

    @patch.object(report.meta, "_get", side_effect=RuntimeError("x"))
    def test_meta_missing_stays_missing(self, *m):
        now = dt("2026-11-13T13:38:00-05:00")
        ad = report._ad_totals(now, now, now)
        self.assertIsNone(ad["total"])

    def test_spend_line(self):
        self.assertEqual(report._spend_line({"total": 10, "meta": 10, "tiktok": None}), "Ads $10.00")
        self.assertEqual(report._spend_line({"total": None, "meta": None, "tiktok": None}), "Ads unavailable")

    def test_scoreboard_and_recap_have_no_tiktok(self):
        start = dt("2026-11-13T00:00:00-05:00"); now = dt("2026-11-13T13:38:00-05:00")
        order = {"cancelledAt": None, "customerJourneySummary": {"lastVisit": {"utmParameters": {"source": "tiktok"}}}}
        costs = {"revenue": 100, "fees": 2, "cogs": 20, "shipping": 3, "returns": 0, "units_cost": 18, "packaging": 2, "unmapped": [], "assumed_books": [], "tags": [], "lines": 1, "missing_cogs": []}
        ad = {"total": 10, "meta": 10, "tiktok": None, "note": ""}
        with patch.object(report, "_range", return_value=(start, None, "Today", now)), patch.object(report.shopify, "orders", return_value=[order]), patch.object(report.costs, "split_marketplace", return_value=([order], [])), patch.object(report.costs, "split_wholesale", return_value=([order], 0)), patch.object(report, "_mp_cohort", return_value=[]), patch.object(report.costs, "load_cogs", return_value={}), patch.object(report.costs, "order_costs", return_value=costs), patch.object(report, "_subs_line", return_value=""), patch.object(report.costs, "marketplace_line", return_value=""), patch.object(report, "_ad_totals", return_value=ad):
            msg = report.scoreboard()
        self.assertNotIn("TikTok", msg); self.assertIn("Ads $10.00", msg); self.assertIn("Profit $65", msg); self.assertIn("ROAS 10.00x", msg)
        totals = {"revenue": 100, "costs": 25, "orders": 1, "books": {}, "unexpanded": {}, "prods": {}}
        with patch.object(report.shopify, "orders", return_value=[]), patch.object(report.costs, "split_marketplace", return_value=([], [])), patch.object(report.costs, "split_wholesale", return_value=([], 0)), patch.object(report, "_mp_cohort", return_value=[]), patch.object(report.costs, "load_cogs", return_value={}), patch.object(report, "_week_totals", side_effect=lambda *a: deepcopy(totals)), patch.object(report.klaviyo, "new_profiles", return_value=None), patch.object(report.costs, "marketplace_line", return_value=""), patch.object(report, "_ad_totals", side_effect=lambda *a: deepcopy(ad)):
            msg = report.weekly_recap()
        self.assertNotIn("TikTok", msg); self.assertIn("Ads $10.00", msg); self.assertIn("Profit $65", msg)
        print("\n--- sample scoreboard ---\n" + report.scoreboard.__doc__ if False else "")

if __name__ == "__main__": unittest.main()
