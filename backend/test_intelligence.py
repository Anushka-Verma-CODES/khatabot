import unittest
try:
    from .intelligence import TransactionIntelligenceEngine
except ImportError:
    from intelligence import TransactionIntelligenceEngine

class TestTransactionIntelligenceEngine(unittest.TestCase):
    def setUp(self):
        self.engine = TransactionIntelligenceEngine(match_threshold=80)
        self.active_customers = [
            {"id": 1, "name": "Ramesh"},
            {"id": 2, "name": "Suresh"},
            {"id": 3, "name": "Ramesha"}
        ]

    def test_parse_natural_language_basic(self):
        res = self.engine.parse_natural_language("Ramesh 500")
        self.assertEqual(res["customer"], "Ramesh")
        self.assertEqual(res["amount"], 500.0)
        self.assertEqual(res["items"], [])

    def test_parse_natural_language_explicit_pattern(self):
        res = self.engine.parse_natural_language("Ramesh took biscuits worth 350")
        self.assertEqual(res["customer"], "Ramesh")
        self.assertEqual(res["amount"], 350.0)
        self.assertEqual(res["items"], ["biscuits"])

    def test_parse_natural_language_complex(self):
        res = self.engine.parse_natural_language("Suresh paid 200 for rice")
        self.assertEqual(res["customer"], "Suresh")
        self.assertEqual(res["amount"], 200.0)
        self.assertIn("rice", res["items"])

    def test_resolve_exact_match(self):
        res = self.engine.resolve_customer("Suresh", self.active_customers)
        self.assertEqual(res["status"], "exact_match")
        self.assertEqual(res["customer"]["name"], "Suresh")
        self.assertEqual(res["customer"]["match_score"], 100.0)

    def test_resolve_fuzzy_match(self):
        # Ramseh -> Ramesh (if Ramesha is also present, let's see how scores play out)
        res = self.engine.resolve_customer("Ramseh", [{"id": 1, "name": "Ramesh"}])
        self.assertEqual(res["status"], "exact_match")
        self.assertEqual(res["customer"]["name"], "Ramesh")

    def test_resolve_ambiguous(self):
        # Ramesh vs Ramesha will have similar scores
        res = self.engine.resolve_customer("Rames", self.active_customers)
        self.assertEqual(res["status"], "ambiguous")
        self.assertTrue(len(res["candidates"]) > 1)
        names = [c["name"] for c in res["candidates"]]
        self.assertIn("Ramesh", names)

    def test_resolve_new_customer(self):
        res = self.engine.resolve_customer("Geeta", self.active_customers)
        self.assertEqual(res["status"], "new_customer")

    def test_process_transaction_exact(self):
        res = self.engine.process_transaction("Suresh took milk worth 100", self.active_customers)
        self.assertEqual(res["status"], "exact_match")
        self.assertEqual(res["customer"]["name"], "Suresh")
        self.assertEqual(res["amount"], 100.0)
        self.assertEqual(res["items"], ["milk"])
        self.assertFalse(res["confirmation_required"])

    def test_process_transaction_ambiguous(self):
        res = self.engine.process_transaction("Rames took milk worth 100", self.active_customers)
        self.assertEqual(res["status"], "ambiguous")
        self.assertTrue(res["confirmation_required"])
        self.assertTrue("candidates" in res)

    def test_process_transaction_new(self):
        res = self.engine.process_transaction("Geeta 50", self.active_customers)
        self.assertEqual(res["status"], "new_customer")
        self.assertTrue(res["confirmation_required"])
        self.assertEqual(res["customer"]["name"], "Geeta")

if __name__ == "__main__":
    unittest.main()
