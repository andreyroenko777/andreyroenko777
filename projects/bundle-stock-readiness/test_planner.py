import csv
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import create_app
from planner import plan

DEMO = Path(__file__).resolve().parent / "demo"


def demo():
    return {path.stem: path.read_text(encoding="utf-8") for path in DEMO.glob("*.csv")}


class PlanningTests(unittest.TestCase):
    def test_demo_reserves_only_complete_orders(self):
        result = plan(demo())
        first, blocked, last = result["orders"]
        self.assertEqual([x["id"] for x in (first, blocked, last)], ["ЗК-101", "ЗК-102", "ЗК-103"])
        self.assertEqual([x["ready"] for x in (first, blocked, last)], [True, False, True])
        screws = next(line for line in blocked["lines"] if line["part"] == "ВИНТ")
        self.assertEqual((screws["required"], screws["free"], screws["missing"]), (3, 2, 1))
        total = next(line for line in result["summary"] if line["part"] == "ВИНТ")
        self.assertEqual((total["booked"], total["initial"], total["required"], total["allocated"],
                          total["remaining"], total["missing"]), (2, 8, 11, 8, 0, 3))

    def test_timezone_and_identifier_break_priority_tie(self):
        sources = {
            "bom": "\ufeffbundle;component;qty\n001;PART;1\n",
            "stock": "sku,on_hand,committed\nPART,1,0\n",
            "orders": "order_id,bundle,qty,priority,created_at\n"
                      "Z,001,1,1,2026-12-20T08:30:00+03:00\n"
                      "C,001,1,1,2026-12-20T06:00:00Z\n"
                      "A,001,1,1,2026-12-20T05:30:00Z\n",
        }
        queue = plan(sources)["orders"]
        self.assertEqual([order["id"] for order in queue], ["A", "Z", "C"])
        self.assertEqual([order["ready"] for order in queue], [True, False, False])
        self.assertEqual(queue[0]["bundle"], "001")

    def test_cycle_reports_closed_path(self):
        sources = demo()
        sources["bom"] = "bundle,component,qty\nA,B,1\nB,C,1\nC,B,1\n"
        with self.assertRaisesRegex(ValueError, "B → C → B"):
            plan(sources)

    def test_reserved_and_absent_inventory(self):
        sources = demo()
        sources["stock"] = "sku,on_hand,committed\nВИНТ,11,11\n"
        result = plan(sources)
        self.assertEqual(result["ready_count"], 0)
        self.assertEqual({row["part"]: row["missing"] for row in result["summary"]}, {
            "ВИНТ": 11, "КРОНШТЕЙН": 3,
        })

    def test_invalid_inputs_report_row(self):
        samples = [
            ("stock", "\nВИНТ,11,0\n", "строка 5.*уже указан"),
            ("stock", "\nХ,5,6\n", "строка 5.*выше физического"),
            ("bom", "\nУЗЕЛ,ВИНТ,1\n", "строка 8.*уже определена"),
            ("orders", "ЗК-101,НБ-ПОЛКА,1,1,2026-12-20T08:00:00Z\n", "строка 5.*уже указан"),
            ("orders", "ЗК-104,ДРУГОЙ,1,1,2026-12-20T08:00:00Z\n", "строка 5.*отсутствует"),
            ("orders", "ЗК-104,НБ-ПОЛКА,1,1,2026-12-20T08:00:00+03:60\n", "строка 5.*часовым поясом"),
            ("orders", "ЗК-104,НБ-ПОЛКА,-1,1,2026-12-20T08:00:00Z\n", "строка 5.*целым числом"),
        ]
        for key, row, message in samples:
            with self.subTest(key=key, row=row):
                sources = demo()
                sources[key] += row
                with self.assertRaisesRegex(ValueError, message):
                    plan(sources)

    def test_http_history_and_downloads_across_app_restart(self):
        with TemporaryDirectory() as directory:
            directory = Path(directory)
            client = create_app(directory).test_client()
            invalid = client.post("/plans", data={**demo(), "title": "Свой склад", "bom": "bundle,component,qty\nX,X,1"})
            self.assertEqual(invalid.status_code, 422)
            self.assertIn("X → X", invalid.text)
            self.assertNotIn("Свой склад", client.get("/").text)
            saved = client.post("/plans", data={**demo(), "title": "Свой склад"})
            self.assertEqual(saved.status_code, 303)
            client = create_app(directory).test_client()
            self.assertIn("Свой склад", client.get("/").text)
            self.assertIn("ЗК-103", client.get(saved.location).text)
            content = client.get(saved.location + "/export/components.csv").data.decode("utf-8-sig")
            rows = {row["Артикул"]: row for row in csv.DictReader(StringIO(content), delimiter=";")}
            self.assertEqual(rows["ВИНТ"]["Дефицит на весь спрос"], "3")
            source = client.get(saved.location + "/sources/orders.csv").data.decode("utf-8-sig")
            self.assertEqual(source, demo()["orders"])


if __name__ == "__main__":
    unittest.main()
