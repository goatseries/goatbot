import unittest
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch
from bot import costs, etsy

def usd(c): return {"amount": c, "divisor": 100, "currency_code": "USD"}

GIFT = {"receipt_id": 4262493908, "created": datetime(2026, 12, 2, 14, 30, tzinfo=timezone.utc), "status": "paid",
        "gross": Decimal("96.92"), "tax": Decimal("3.93"), "revenue": Decimal("92.99"),
        "items": [{"title": "GOAT Series Kids Sports Gift Set \u2013 Plush, Books, Stickers, Tattoos", "sku": "", "quantity": 1, "transaction_id": 5328808970}]}
LEDGER = [
    {"ledger_type": "offsite_ads_fee", "amount": -1395, "reference_type": "receipt", "reference_id": 4262493908},
    {"ledger_type": "shipping_transaction", "amount": -58, "reference_type": "receipt", "reference_id": 4262493908},
    {"ledger_type": "transaction", "amount": -546, "reference_type": "transaction", "reference_id": 5328808970},
    {"ledger_type": "sales_tax", "amount": -393, "reference_type": "receipt", "reference_id": 4262493908},
    {"ledger_type": "transaction", "amount": -999, "reference_type": "transaction", "reference_id": 1},
]
def fake_get(path, params=None):
    return {"results": [{"status": "SETTLED", "amount_fees": usd(316)}]}

class EtsyProfitTests(unittest.TestCase):
    def setUp(self): etsy._FEE_CACHE.clear()

    def run_profit(self, receipt, ledger=LEDGER, get=fake_get):
        with patch.object(etsy, "_shop_id", return_value=1), patch.object(etsy, "_ledger", return_value=ledger), patch.object(etsy, "_get", side_effect=get):
            return etsy.profits([receipt])[receipt["receipt_id"]]

    def test_fees_match_ians_69_84(self):
        with patch.object(etsy, "_shop_id", return_value=1), patch.object(etsy, "_ledger", return_value=LEDGER), patch.object(etsy, "_get", side_effect=fake_get):
            f = etsy.receipt_fees([GIFT])[4262493908]
        self.assertEqual(f, Decimal("23.15"))
        self.assertEqual(GIFT["revenue"] - f, Decimal("69.84"))

    def test_gift_set_profit(self):
        p = self.run_profit(GIFT)
        # 92.99 - 23.15 fees - (13.40 cost + 0.93 bundle box + 0.80 gift box) - 6.19 ground label (4 books)
        self.assertTrue(p["ok"]); self.assertTrue(p["estimated"])
        self.assertEqual(p["profit"], Decimal("48.52"))

    def test_fees_not_posted_means_unavailable_not_zero(self):
        p = self.run_profit(GIFT, ledger=[])
        self.assertFalse(p["ok"]); self.assertIn("fees", p["why"])

    def test_unsettled_payment_is_unavailable(self):
        p = self.run_profit(GIFT, get=lambda path, params=None: {"results": [{"status": "PENDING", "amount_fees": usd(316)}]})
        self.assertFalse(p["ok"])

    def test_ledger_failure_is_unavailable(self):
        with patch.object(etsy, "_shop_id", return_value=1), patch.object(etsy, "_ledger", side_effect=etsy.Unavailable("x")), patch.object(etsy, "_get", side_effect=fake_get):
            self.assertFalse(etsy.profits([GIFT])[4262493908]["ok"])

    def test_two_book_receipt(self):
        r = {"receipt_id": 4261104760, "created": datetime(2026, 12, 1, 20, 2, tzinfo=timezone.utc), "status": "paid",
             "gross": Decimal("48.57"), "tax": Decimal("2.60"), "revenue": Decimal("45.97"),
             "items": [{"title": "Michael Jordan, The GOAT - Kids' Book, Inspiring Story", "sku": "", "quantity": 1, "transaction_id": 11},
                       {"title": "Babe Ruth, The GOAT - Children\u2019s Book about Baseball Legend Book for Kids", "sku": "", "quantity": 1, "transaction_id": 12}]}
        led = [{"ledger_type": "offsite_ads_fee", "amount": -690, "reference_type": "receipt", "reference_id": 4261104760},
               {"ledger_type": "shipping_transaction", "amount": -39, "reference_type": "receipt", "reference_id": 4261104760},
               {"ledger_type": "transaction", "amount": -130, "reference_type": "transaction", "reference_id": 11},
               {"ledger_type": "transaction", "amount": -130, "reference_type": "transaction", "reference_id": 12}]
        p = self.run_profit(r, led, lambda path, params=None: {"results": [{"status": "SETTLED", "amount_fees": usd(171)}]})
        # fees 11.60; cost 2.70 + 0.59 envelope; label 5.13 (2 books)
        self.assertEqual(p["fees"], Decimal("11.60"))
        self.assertEqual(p["profit"], Decimal("25.95"))

    def test_alert_text(self):
        p = self.run_profit(GIFT)
        msg = etsy.sale_message(GIFT, p)
        self.assertIn("ETSY SALE - $48.52 profit (estimated)", msg); self.assertIn("Sale $92.99 \u00b7 Etsy fees $23.15", msg)
        self.assertIn("Etsy receipt 4262493908", msg)

    def test_alert_without_profit_unchanged(self):
        self.assertNotIn("Profit", etsy.sale_message(GIFT))

    def test_unmapped_item_is_not_profit(self):
        r = dict(GIFT, items=[{"title": "Mystery thing", "sku": "", "quantity": 1, "transaction_id": 5328808970}])
        with patch.object(costs, "load_config", wraps=costs.load_config):
            p = self.run_profit(r)
        # unmapped default is a flagged assumed book, so it is an estimate, not silently exact
        self.assertTrue(p["ok"] and p["estimated"])

    def test_html_entities_unescaped(self):
        n = etsy._normalize({"created_timestamp": 1796221819, "is_paid": True, "status": "paid", "receipt_id": 1,
                             "grandtotal": usd(1000), "total_tax_cost": usd(0),
                             "transactions": [{"title": "Kids&#39; Book", "quantity": 1, "transaction_id": 9}]})
        self.assertEqual(n["items"][0]["title"], "Kids' Book"); self.assertEqual(n["items"][0]["transaction_id"], 9)

class ExpressLabelTests(unittest.TestCase):
    def order(self, ship_title, books=7):
        money = lambda v: {"shopMoney": {"amount": str(v)}}
        return {"totalPriceSet": money("142.73"), "totalTaxSet": money("10.73"), "currentTotalTaxSet": money("10.73"),
                "totalRefundedSet": money("0"), "transactions": [],
                "shippingLines": {"nodes": [{"title": ship_title}]} if ship_title else {"nodes": []},
                "lineItems": {"nodes": [{"title": "FULL ROSTER Bundle", "name": "FULL ROSTER Bundle", "quantity": 1, "sku": None,
                                         "variant": {"title": "Default Title"}, "product": {"title": "FULL ROSTER Bundle", "productType": "", "tags": []}}]}}

    def test_express_flat_label(self):
        k = costs.order_costs(self.order("Express"), {})
        self.assertEqual(k["shipping"], 13.0)

    def test_standard_unchanged(self):
        self.assertEqual(costs.order_costs(self.order("Standard"), {})["shipping"], 7.34)
        self.assertEqual(costs.order_costs(self.order(None), {})["shipping"], 7.34)

if __name__ == "__main__":
    unittest.main()
