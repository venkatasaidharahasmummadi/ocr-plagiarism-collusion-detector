"""Unit tests for PlagGuard Plagiarism Checker."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.comparator import compare_pair, detect_mcq_collusion, jaccard_ngrams, tfidf_cosine
from backend.database import PlagiarismDB
from shared_ocr import OcrPipeline


class TestPlagGuard(unittest.TestCase):
    def test_tfidf_and_jaccard_similarity(self):
        a = "Database normalization organizes relational tables to reduce redundancy and update anomalies."
        b = "Database normalization organizes relational tables to reduce redundancy and update anomalies."
        c = "Neural networks learn representations using gradient descent and backpropagation."
        self.assertGreater(tfidf_cosine(a, b), 0.98)
        self.assertLess(tfidf_cosine(a, c), 0.1)
        jac_same, phr = jaccard_ngrams(a, b, 3)
        self.assertEqual(jac_same, 1.0)
        self.assertGreater(len(phr), 3)

    def test_compare_pair_risk_tiers(self):
        d1 = {"id": "D1", "title": "A", "author": "S1", "text": "First normal form enforces atomic values and second normal form removes partial dependencies."}
        d2 = {"id": "D2", "title": "B", "author": "S2", "text": "First normal form enforces atomic values and second normal form removes partial dependencies."}
        d3 = {"id": "D3", "title": "C", "author": "S3", "text": "TCP uses a three-way handshake for reliable ordered delivery."}
        high = compare_pair(d1, d2)
        low = compare_pair(d1, d3)
        self.assertEqual(high["risk"], "high")
        self.assertEqual(low["risk"], "low")
        self.assertGreater(len(high["matching_sentences"]), 0)

    def test_shared_wrong_mcq_collusion(self):
        key = ["A", "C", "D", "B", "A"]
        rows = [
            {"name": "Rohit", "answers": ["B", "A", "C", "B", "A"]},
            {"name": "Vikram", "answers": ["B", "A", "C", "B", "A"]},
            {"name": "Priya", "answers": ["A", "C", "D", "B", "A"]},
        ]
        res = detect_mcq_collusion(key, rows)
        self.assertEqual(res[0]["shared_wrong_count"], 3)
        self.assertEqual(res[0]["risk"], "high")

    def test_shared_ocr_and_sqlite(self):
        ocr = OcrPipeline()
        toks = [t.to_dict() for t in ocr.tokenize_and_flag("A databa5e needs normaiization [unclear]")]
        self.assertGreaterEqual(ocr.summarize(toks).pending_count, 3)
        with tempfile.TemporaryDirectory() as tmp:
            db = PlagiarismDB(os.path.join(tmp, "test.db"))
            self.assertEqual(len(db.list_documents()), 5)
            created = db.add_document("New Doc", "Test", "Sample text for testing database storage.")
            self.assertEqual(len(db.list_documents()), 6)
            db.set_decision("DOC01__DOC02", "flagged", "Viva scheduled")
            self.assertEqual(db.list_decisions()["DOC01__DOC02"]["status"], "flagged")
            self.assertTrue(db.delete_document(created["id"]))


if __name__ == "__main__":
    unittest.main()
