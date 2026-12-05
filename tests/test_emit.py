import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from plearun.emit import dumps, make_finding, verify_quote  # noqa: E402
from plearun.models import Row  # noqa: E402

ROW = Row("camera_log.csv", 7, "2026-03-02T21:14:38-05:00,CAM-07,62,45", "speed_reading", "CAM-07")


class VerifyQuote(unittest.TestCase):
    def test_exact_substring_only(self):
        self.assertTrue(verify_quote(ROW, "CAM-07,62,45"))
        self.assertTrue(verify_quote(ROW, ROW.raw))
        self.assertFalse(verify_quote(ROW, "CAM-07, 62, 45"))  # whitespace differs
        self.assertFalse(verify_quote(ROW, "cam-07"))  # case differs
        self.assertFalse(verify_quote(ROW, "62 mph"))

    def test_empty_blank_and_wrong_types_are_rejected(self):
        for bad in ("", "   ", None, 62, ["62"]):
            self.assertFalse(verify_quote(ROW, bad), repr(bad))
        self.assertFalse(verify_quote(None, "62"))


class MakeFinding(unittest.TestCase):
    def test_match_and_conflict_carry_cite_and_quote(self):
        for kind in ("match", "conflict"):
            f, note = make_finding("claim text", kind, ROW, "CAM-07,62,45")
            self.assertEqual(f, {"claim": "claim text", "finding": kind,
                                 "cite": {"file": "camera_log.csv", "row": 7}, "quote": "CAM-07,62,45"})
            self.assertEqual(note, "")

    def test_fake_quote_is_downgraded_and_stripped(self):
        for kind in ("match", "conflict"):
            f, note = make_finding("c", kind, ROW, "this text is not in the row")
            self.assertEqual(f, {"claim": "c", "finding": "not_settled"})
            self.assertIn("quote", note)

    def test_missing_pieces_are_downgraded(self):
        self.assertEqual(make_finding("c", "match", None, "x")[0]["finding"], "not_settled")
        self.assertEqual(make_finding("c", "match", ROW, None)[0]["finding"], "not_settled")
        self.assertEqual(make_finding("c", "conflict", ROW, "")[0]["finding"], "not_settled")

    def test_bad_citation_is_downgraded(self):
        for file, row in (("", 7), ("camera_log.csv", 0), ("camera_log.csv", -1), ("camera_log.csv", "7"), (None, 7)):
            r = Row(file, row, ROW.raw, "speed_reading", "CAM-07")
            f, _ = make_finding("c", "match", r, "CAM-07")
            self.assertEqual(f, {"claim": "c", "finding": "not_settled"}, (file, row))

    def test_other_outcomes_never_carry_cite_or_quote(self):
        for kind in ("not_settled", "not_checkable"):
            f, _ = make_finding("c", kind, ROW, "CAM-07")  # even when handed a row and quote
            self.assertEqual(f, {"claim": "c", "finding": kind})

    def test_unknown_outcome_becomes_not_settled(self):
        self.assertEqual(make_finding("c", "probably", ROW, "CAM-07")[0], {"claim": "c", "finding": "not_settled"})


class Dumps(unittest.TestCase):
    def test_output_is_ascii_json_with_one_key(self):
        text = dumps([make_finding("café – stopped", "not_settled")[0]])
        self.assertTrue(text.isascii())
        data = json.loads(text)
        self.assertEqual(list(data), ["findings"])
        self.assertEqual(data["findings"][0]["claim"], "café – stopped")

    def test_empty(self):
        self.assertEqual(json.loads(dumps([])), {"findings": []})


if __name__ == "__main__":
    unittest.main()
