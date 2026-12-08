import unittest
from decimal import Decimal
from bot import costs, etsy
T = 'The GOAT Series Gift Set \u2013 Sports Books, Stickers, Tattoos & Tote Bag'
class T_(unittest.TestCase):
    def test_four_books_not_tote(self):
        li = {'title': T, 'name': T, 'sku': '', 'quantity': 1, 'product': {'title': T, 'productType': '', 'tags': []}}
        it = costs.classify(li)
        self.assertEqual(costs.books_in(li, it), 4)
        self.assertEqual(it['unit_cost'], 6.4)
    def test_profit(self):
        r = {'receipt_id': 1, 'gross': Decimal('80.99'), 'tax': Decimal('0'), 'revenue': Decimal('80.99'), 'items': [{'title': T, 'sku': '', 'quantity': 1}]}
        k = costs.order_costs(etsy._as_order(r, Decimal('20.26')), costs.load_cogs())
        self.assertEqual(round(k['revenue'] - k['fees'] - k['cogs'] - k['shipping'] - k['returns'], 2), 46.74)
if __name__ == "__main__": unittest.main()
