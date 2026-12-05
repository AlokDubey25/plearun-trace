import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from plearun.timeutil import detect_tz_seconds, find_incident_date, parse_time  # noqa: E402

EST = -5 * 3600
STOP_TIME = 1772504040.0  # 2026-03-02 21:14:00 at UTC-05:00


class ParseTime(unittest.TestCase):
    def test_iso_with_offset(self):
        t = parse_time("2026-03-02T21:14:00-05:00")
        self.assertEqual((t.utc, t.quality, t.precision_s), (STOP_TIME, "absolute", 1.0))

    def test_offset_spellings_agree(self):
        for s in ("2026-03-02T21:14:00-0500", "2026-03-02T21:14:00-05", "2026-03-03T02:14:00Z",
                  "2026-03-03T07:44:00+05:30", "2026-03-03 02:14:00+0000"):
            self.assertEqual(parse_time(s).utc, STOP_TIME, s)

    def test_epoch_units(self):
        for v in (1772504040000, "1772504040000", 1772504040, "1772504040", 1772504040000000, 1772504040000000000):
            t = parse_time(v)
            self.assertEqual((t.utc, t.quality), (STOP_TIME, "absolute"), v)

    def test_fractional_seconds(self):
        t = parse_time("2026-03-02T21:14:00.250-05:00")
        self.assertAlmostEqual(t.utc, STOP_TIME + 0.25)
        self.assertEqual(t.precision_s, 0.001)

    def test_naive_datetime_uses_hint_zone_and_says_so(self):
        t = parse_time("2026-03-02 21:10:19", hint_tz_s=EST)
        self.assertEqual((t.utc, t.quality), (STOP_TIME - 221, "naive"))
        self.assertIn("assumed_tz", t.flags)
        self.assertNotIn("assumed_utc", t.flags)

    def test_naive_without_zone_hint_is_flagged_utc(self):
        t = parse_time("2026-03-02 21:14:00")
        self.assertIn("assumed_utc", t.flags)

    def test_clock_only_needs_a_date(self):
        t = parse_time("21:16", hint_date=date(2026, 3, 2), hint_tz_s=EST)
        self.assertEqual((t.utc, t.quality, t.precision_s), (STOP_TIME + 120, "naive", 60.0))
        self.assertIn("assumed_date", t.flags)
        nodate = parse_time("21:16")
        self.assertIsNone(nodate.utc)
        self.assertFalse(nodate.usable)

    def test_twelve_hour_clock(self):
        d = dict(hint_date=date(2026, 3, 2), hint_tz_s=EST)
        self.assertEqual(parse_time("9:05 pm", **d).utc, parse_time("21:05", **d).utc)
        self.assertEqual(parse_time("12:00 AM", **d).utc, parse_time("00:00", **d).utc)
        self.assertEqual(parse_time("12:30 pm", **d).utc, parse_time("12:30", **d).utc)
        self.assertFalse(parse_time("13:00 pm", **d).usable)

    def test_seconds_in_clock_raise_precision(self):
        t = parse_time("21:16:30", hint_date=date(2026, 3, 2), hint_tz_s=EST)
        self.assertEqual(t.precision_s, 1.0)

    def test_garbage_is_unknown_never_an_error(self):
        for v in ("", "   ", "abc", "2026-13-40T00:00:00Z", "2026-02-30 10:00:00", "25:61", "24:00",
                  "2026-03-02", None, True, float("nan"), float("inf"), -5, 12345, "99999999999999999999999"):
            t = parse_time(v, hint_date=date(2026, 3, 2), hint_tz_s=EST)
            self.assertFalse(t.usable, repr(v))
            self.assertEqual(t.quality in ("unknown",) or t.utc is None, True, repr(v))

    def test_bad_timezone_token_is_unknown(self):
        self.assertFalse(parse_time("2026-03-02T21:14:00+99:99").usable)


class Context(unittest.TestCase):
    def test_incident_date(self):
        self.assertEqual(find_incident_date("Incident 2026-03-02, Route 21"), date(2026, 3, 2))
        self.assertEqual(find_incident_date("It happened on March 2, 2026."), date(2026, 3, 2))
        self.assertEqual(find_incident_date("Incident 2026-13-45 then 2026-03-02"), date(2026, 3, 2))
        self.assertIsNone(find_incident_date("no date here"))

    def test_detect_timezone_takes_the_most_common(self):
        texts = ["a 2026-03-02T21:14:00-05:00 b 2026-03-02T21:15:00-05:00", "x 2026-03-02T21:16:00Z"]
        self.assertEqual(detect_tz_seconds(texts), EST)
        self.assertIsNone(detect_tz_seconds(["no zones 21:14:00"]))


if __name__ == "__main__":
    unittest.main()
