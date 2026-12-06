import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from plearun.loaders import decode_text, load_records, sniff  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RECORDS = os.path.join(ROOT, "records")
DAY = date(2026, 3, 2)


def by_file(records, name):
    return [r for r in records.rows if r.file == name]


class SampleFiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rec = load_records(RECORDS, DAY)

    def test_all_four_files_recognised_no_warnings(self):
        self.assertEqual(
            self.rec.files,
            {"bodycam_transcript.vtt": "vtt", "camera_log.csv": "camera",
             "dispatch.json": "json", "notes_cp1252.csv": "notes"},
        )
        self.assertEqual(self.rec.warnings, [])

    def test_row_counts(self):
        self.assertEqual(len(by_file(self.rec, "camera_log.csv")), 34)
        self.assertEqual(len(by_file(self.rec, "notes_cp1252.csv")), 3)
        self.assertEqual(len(by_file(self.rec, "dispatch.json")), 3)
        self.assertEqual(len(by_file(self.rec, "bodycam_transcript.vtt")), 3)

    def test_every_raw_is_a_substring_of_its_file(self):
        for name in self.rec.files:
            with open(os.path.join(RECORDS, name), "rb") as fh:
                text = decode_text(fh.read())
            for r in by_file(self.rec, name):
                if name == "camera_log.csv" or name == "notes_cp1252.csv":
                    text_n = text.replace("\r\n", "\n")
                else:
                    text_n = text.replace("\r\n", "\n")
                self.assertIn(r.raw, text_n, f"{name} row {r.row}")

    def test_camera_rows(self):
        cam = by_file(self.rec, "camera_log.csv")
        self.assertEqual([r.row for r in cam[:3]], [1, 2, 3])
        self.assertEqual(cam[0].raw, "1772502579000,CAM-07,42,45")  # marker line and header not counted
        self.assertEqual(cam[0].fields["speed_mph"], 42)
        self.assertEqual(cam[0].source, "CAM-07")
        self.assertEqual(cam[0].time.utc, 1772502579.0)
        self.assertEqual({r.source for r in cam}, {"CAM-03", "CAM-07"})

    def test_camera_epoch_and_iso_rows_agree(self):
        cam = by_file(self.rec, "camera_log.csv")
        iso = [r for r in cam if r.raw.startswith("2026-03-02T21:15:18")][0]
        epoch = [r for r in cam if r.raw.startswith("1772504118000")][0]
        self.assertEqual(iso.time.utc, epoch.time.utc)

    def test_notes_decoded_and_naive(self):
        notes = by_file(self.rec, "notes_cp1252.csv")
        self.assertEqual(notes[0].fields["text"], "Vehicle observed, plate unknown")  # comma inside quotes
        self.assertEqual(notes[2].time.utc, 1772504160.0)
        self.assertEqual((notes[2].time.quality, notes[2].time.precision_s), ("naive", 60.0))

    def test_dispatch_three_timestamp_styles(self):
        d = by_file(self.rec, "dispatch.json")
        self.assertEqual([r.fields["type"] for r in d], ["911_call", "unit_on_scene", "unit_dispatched"])
        self.assertEqual(d[0].time.quality, "naive")
        self.assertEqual(d[0].time.utc, 1772503819.0)
        self.assertEqual(d[1].time.utc, 1772504239.0)
        self.assertEqual(d[2].time.utc, 1772504040.0)
        self.assertIn('"logged": "2026-03-02 21:10:19"', d[0].raw)  # exact text, quotable
        self.assertNotIn("D-1002", d[0].raw)

    def test_vtt_overlapping_cues_all_kept(self):
        v = by_file(self.rec, "bodycam_transcript.vtt")
        self.assertEqual([r.time.utc for r in v], [0.0, 3.5, 6.0])
        self.assertLess(v[1].fields["start"], v[0].fields["end"])  # cue 2 starts before cue 1 ends
        self.assertEqual(v[0].time.quality, "relative")
        self.assertEqual(v[0].fields["speaker"], "Officer Lee")
        self.assertEqual(v[0].fields["speech"], "58 in a 45.")

    def test_timezone_detected_from_records(self):
        cam = by_file(self.rec, "camera_log.csv")
        self.assertEqual(cam[0].time.flags, ("epoch_ms",))
        self.assertIn("assumed_tz", by_file(self.rec, "dispatch.json")[0].time.flags)
        self.assertNotIn("assumed_utc", by_file(self.rec, "dispatch.json")[0].time.flags)


class MessyInput(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def write(self, name, data):
        with open(os.path.join(self.dir, name), "wb") as fh:
            fh.write(data if isinstance(data, bytes) else data.encode("utf-8"))

    def test_type_comes_from_content_not_name(self):
        shutil.copy(os.path.join(RECORDS, "camera_log.csv"), os.path.join(self.dir, "a.txt"))
        shutil.copy(os.path.join(RECORDS, "dispatch.json"), os.path.join(self.dir, "b.dat"))
        shutil.copy(os.path.join(RECORDS, "bodycam_transcript.vtt"), os.path.join(self.dir, "c"))
        shutil.copy(os.path.join(RECORDS, "notes_cp1252.csv"), os.path.join(self.dir, "d.csv.bak"))
        rec = load_records(self.dir, DAY)
        self.assertEqual(sorted(rec.files.values()), ["camera", "json", "notes", "vtt"])
        self.assertEqual(len(rec.rows), 43)

    def test_windows_1252_bytes(self):
        self.write("n.csv", b"ID,Author,Note,Time\r\nN-1,Off\xe9,caf\xe9 \x96 stopped,21:16\r\n")
        rec = load_records(self.dir, DAY)
        self.assertIn("café – stopped", rec.rows[0].fields["text"])

    def test_utf8_with_bom_notes(self):
        self.write("n.csv", b"\xef\xbb\xbfID,Author,Note,Time\nN-1,A,caf\xc3\xa9,21:16\n")
        rec = load_records(self.dir, DAY)
        self.assertEqual(rec.rows[0].fields["text"], "café")

    def test_quoted_field_spanning_lines_keeps_raw(self):
        self.write("n.csv", 'ID,Author,Note,Time\nN-1,A,"line one\nline two",21:16\nN-2,A,ok,21:17\n')
        rec = load_records(self.dir, DAY)
        self.assertEqual(len(rec.rows), 2)
        self.assertEqual(rec.rows[0].raw, 'N-1,A,"line one\nline two",21:16')
        self.assertEqual(rec.rows[1].row, 2)

    def test_blank_and_ragged_camera_rows(self):
        self.write("c.csv", "#PLEARUN x\r\ntimestamp,device,speed_mph,zone_mph\r\n\r\n"
                             "1772504040000,CAM-01,--,45\r\n1772504041000,CAM-01\r\n"
                             "1772504042000,CAM-01,58 mph,45.0\r\n")
        rec = load_records(self.dir, DAY)
        self.assertEqual([r.row for r in rec.rows], [1, 2, 3])
        self.assertIsNone(rec.rows[0].fields["speed_mph"])
        self.assertIsNone(rec.rows[1].fields["zone_mph"])
        self.assertEqual((rec.rows[2].fields["speed_mph"], rec.rows[2].fields["zone_mph"]), (58, 45))

    def test_bad_timestamp_row_is_kept_but_unusable(self):
        self.write("c.csv", "timestamp,device,speed_mph,zone_mph\nnot-a-time,CAM-01,50,45\n")
        rec = load_records(self.dir, DAY)
        self.assertEqual(len(rec.rows), 1)
        self.assertFalse(rec.rows[0].time.usable)

    def test_vtt_variants(self):
        self.write("v.vtt", "﻿WEBVTT - header text\n\nNOTE a comment\nover two lines\n\n"
                            "intro\n01:02:03.500 --> 01:02:05.000 align:start\n<v Lee>Stopped now</v>\nsecond line\n\n"
                            "00:10.000 --> 00:12.000\nShort form\n\n"
                            "bad --> worse\nx\n")
        rec = load_records(self.dir, DAY)
        cues = [r for r in rec.rows]
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0].time.utc, 3723.5)
        self.assertEqual(cues[0].fields["text"], "Stopped now second line")
        self.assertEqual(cues[1].time.utc, 10.0)
        self.assertTrue(any("bad timing" in w for w in rec.warnings))

    def test_broken_files_become_warnings_not_crashes(self):
        self.write("empty.csv", b"")
        self.write("trunc.json", '{"events": [{"id": 1, "logged": ')
        self.write("junk.bin", bytes(range(256)))
        self.write("onlyheader.csv", "timestamp,device,speed_mph,zone_mph\n")
        self.write("good.vtt", "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhello\n")
        os.mkdir(os.path.join(self.dir, "subdir"))
        rec = load_records(self.dir, DAY)
        self.assertEqual(len(rec.rows), 1)
        self.assertTrue(rec.warnings)

    def test_missing_directory(self):
        rec = load_records(os.path.join(self.dir, "nope"), DAY)
        self.assertEqual(rec.rows, [])
        self.assertTrue(rec.warnings)

    def test_json_braces_inside_strings_do_not_confuse_raw_text(self):
        self.write("d.json", '{"events":[{"id":"A","logged":"2026-03-02 21:00:00","note":"a } b { c"},'
                             '{"id":"B","logged":"2026-03-02 21:01:00","note":"q\\"}"}]}')
        rec = load_records(self.dir, DAY)
        self.assertEqual(len(rec.rows), 2)
        self.assertEqual(rec.rows[1].raw, '{"id":"B","logged":"2026-03-02 21:01:00","note":"q\\"}"}')
        self.assertEqual(rec.warnings, [])

    def test_json_top_level_list_and_other_time_keys(self):
        self.write("d.json", '[{"type":"x","timestamp":1772504040000},{"type":"y","time":"2026-03-02T21:15:00-05:00"}]')
        rec = load_records(self.dir, DAY)
        self.assertEqual([r.time.utc for r in rec.rows], [1772504040.0, 1772504100.0])

    def test_sniff(self):
        self.assertEqual(sniff("WEBVTT\n"), "vtt")
        self.assertEqual(sniff('  {"a":1}'), "json")
        self.assertEqual(sniff("#X\ntimestamp,device,speed_mph,zone_mph\n"), "camera")
        self.assertEqual(sniff("ID,Author,Note,Time\n"), "notes")
        self.assertEqual(sniff("hello world"), "unknown")

    def test_hostile_text_does_not_make_loading_slow(self):
        cues = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n" + "<" * 150000 + "\n\n00:00:03.000 --> 00:00:04.000\n" + "[" * 150000 + "\n"
        self.write("v.vtt", cues)
        start = time.time()
        rec = load_records(self.dir, DAY)
        self.assertEqual(len(rec.rows), 2)
        self.assertLess(time.time() - start, 3.0)

    def test_one_huge_csv_field_is_fine(self):
        self.write("n.csv", "ID,Author,Note,Time\n1,a,\"" + "x" * 500000 + "\",21:16\n2,a,ok,21:17\n")
        rec = load_records(self.dir, DAY)
        self.assertEqual(len(rec.rows), 2)

    def test_unterminated_quote_keeps_earlier_rows(self):
        self.write("n.csv", "ID,Author,Note,Time\n1,a,fine,21:16\n2,a,\"never closed,21:17\n")
        rec = load_records(self.dir, DAY)
        self.assertGreaterEqual(len(rec.rows), 1)
        self.assertEqual(rec.rows[0].fields["text"], "fine")

    def test_deeply_nested_json_is_a_warning_not_a_crash(self):
        self.write("d.json", "[" * 200000)
        rec = load_records(self.dir, DAY)
        self.assertEqual(rec.rows, [])
        self.assertTrue(rec.warnings)

    def test_large_camera_file_loads_fast(self):
        lines = ["#PLEARUN big", "timestamp,device,speed_mph,zone_mph"]
        base = 1772504040000
        lines += [f"{base + i * 1000},CAM-{i % 5:02d},{30 + i % 40},45" for i in range(150000)]
        self.write("big.csv", "\r\n".join(lines) + "\r\n")
        start = time.time()
        rec = load_records(self.dir, DAY)
        elapsed = time.time() - start
        self.assertEqual(len(rec.rows), 150000)
        self.assertLess(elapsed, 15.0, f"took {elapsed:.1f}s")


if __name__ == "__main__":
    unittest.main()
