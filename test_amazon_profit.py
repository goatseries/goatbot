import unittest
from unittest.mock import patch
from bot import costs, report

def order(tags=("A1VR1642OHFXP4", "Amazon", "Amazon-US", "FBM"), total="20.0", qty=1, title="Lionel Messi, The GOAT - Inspiring Soccer Book for Kids [Hardcover]"):
    m = lambda a: {"shopMoney": {"amount": a}}
    return {"id": "gid://shopify/Order/1", "name": "#2095", "tags": list(tags), "displayFinancialStatus": "PAID", "processedAt": "2026-12-03T17:17:04Z",
            "totalPriceSet": m(total), "totalTaxSet": m("0.0"), "totalRefundedSet": m("0.0"), "currentTotalTaxSet": m("0.0"),
            "lineItems": {"nodes": [{"title": title, "name": title, "quantity": qty, "sku": "", "product": {"title": title, "productType": "", "tags": []}, "variant": None}]},
            "shippingLines": {"nodes": [{"title": "Amazon FreeEconomy"}]}}

class AmazonProfitTests(unittest.TestCase):
    def test_fbm_single_book(self):
        p = costs.amazon_profit(order())
        # 20.00 - (15% = 3.00 + 1.80) - book 1.35 - envelope 0.59 - label 4.39
        self.assertTrue(p["ok"]); self.assertEqual(round(p["fees"], 2), 4.80)
        self.assertEqual(round(p["profit"], 2), 8.87); self.assertTrue(p["estimated"])

    def test_fba_order_has_no_profit(self):
        self.assertIsNone(costs.amazon_profit(order(tags=("A1VR1642OHFXP4", "Amazon", "FBA"))))

    def test_zero_price_is_unavailable(self):
        p = costs.amazon_profit(order(total="0.0")); self.assertFalse(p["ok"])

    def test_alert_text(self):
        m = report.amazon_sale_message(order())
        self.assertIn("AMAZON SALE - $8.87 profit (estimated)", m); self.assertIn("Sale $20.00 \u00b7 Amazon fees $4.80", m)

    def test_fba_alert_unchanged(self):
        with patch.object(report, "marketplace_estimate", return_value={"amount": 20.0, "estimated": True}):
            m = report.amazon_sale_message(order(tags=("A1VR1642OHFXP4", "Amazon", "FBA"), total="0.0"))
        self.assertNotIn("profit", m.lower())

    def test_scoreboard_line(self):
        self.assertIn("profit $9*", report._compact_marketplace_one([order()]))

if __name__ == "__main__": unittest.main()
