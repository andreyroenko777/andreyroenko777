from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from journal import inspect, parse_time
from warehouse import Warehouse


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        self.example = (Path(__file__).parents[1] / "examples" / "approval-events.csv").read_text(encoding="utf-8")
        self.as_of = parse_time("2026-11-18T16:00:00Z")

    def test_quality_and_shuffled_events(self):
        header, *rows = self.example.splitlines()
        accepted, quality = inspect(self.example, self.as_of)
        rebuilt, reversed_quality = inspect("\n".join([header, *reversed(rows)]), self.as_of)
        self.assertEqual(accepted, rebuilt)
        self.assertEqual(quality, reversed_quality)
        self.assertEqual((quality["rows"], quality["accepted"], quality["duplicates"], quality["excluded"]),
                         (12, 10, 1, 1))

    def test_conflicting_versions_exclude_entire_request(self):
        extra = "A-01,3,finance,APPROVE,FINANCE_REVIEW,APPROVED,2026-11-18T15:00:00Z,2026-11-18T12:00:00Z,"
        events, quality = inspect(self.example + extra + "\n", self.as_of)
        self.assertNotIn("A-01", {event.request_id for event in events})
        self.assertTrue(any("разные записи" in issue["message"] for issue in quality["issues"]))

    def test_sql_metrics_filters_and_reopen(self):
        events, quality = inspect(self.example, self.as_of)
        with TemporaryDirectory() as work:
            path = Path(work) / "report.duckdb"
            report = Warehouse(path)
            identifier = report.add("Образец", self.as_of, events, quality)
            report = Warehouse(path)
            all_stages = report.report(identifier, None, None, None, 1)
            totals = all_stages["total"]
            self.assertEqual((totals["closed"], totals["closed_late"], totals["waiting_late"]), (5, 2, 1))
            self.assertEqual(totals["median_hours"], 3.0)
            self.assertAlmostEqual(totals["p90_hours"], 4.6)
            self.assertEqual(totals["oldest_hours"], 6.0)
            self.assertEqual(len([row for row in all_stages["rows"] if row["request_id"] == "B-02"]), 2)
            deadline = next(row for row in all_stages["rows"] if row["request_id"] == "D-04")
            self.assertFalse(deadline["breached"])
            finance = report.report(identifier, "FINANCE_REVIEW", date(2026, 11, 18), date(2026, 11, 18), 1)
            self.assertEqual(finance["total"]["closed"], 1)
            self.assertEqual(finance["total"]["closed_late"], 1)
            empty = report.report(identifier, None, date(2026, 11, 19), None, 1)
            self.assertEqual(empty["total"]["closed"], 0)
            self.assertIsNone(empty["total"]["p90_hours"])
            self.assertEqual(len(report.timeline(identifier, "B-02")), 4)
            self.assertEqual(len(report.export(identifier, None, None, None).splitlines()), 7)


if __name__ == "__main__":
    unittest.main()
