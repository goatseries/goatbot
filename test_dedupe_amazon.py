import unittest
from bot import costs
A={"id":"1","createdAt":"2026-12-05T22:05:46Z","sourceName":"amazon","app":{"name":"Marketplace Connect"},"customAttributes":[{"key":"Amazon Order Id","value":"X"}]}
D={"id":"2","createdAt":"2026-12-07T02:49:44Z","sourceName":"shopify_draft_order","app":{"name":"Draft Orders"},"customAttributes":[{"key":"Amazon Order Id","value":"X"}]}
N={"id":"3","createdAt":"2026-12-07T02:49:44Z","customAttributes":[]}
class T(unittest.TestCase):
    def test_draft_copy_dropped_with_real(self): self.assertEqual([o["id"] for o in costs.drop_duplicate_amazon([D,A,N])],["1","3"])
    def test_draft_copy_dropped_alone(self): self.assertEqual(costs.drop_duplicate_amazon([D]),[])
    def test_same_id_keeps_earliest(self):
        B=dict(A,id="4",createdAt="2026-12-06T00:00:00Z"); self.assertEqual([o["id"] for o in costs.drop_duplicate_amazon([B,A])],["1"])
    def test_no_id_untouched(self): self.assertEqual(costs.drop_duplicate_amazon([N]),[N])
if __name__=="__main__": unittest.main()
