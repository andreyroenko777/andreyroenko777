from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import create_app
from pricing import quote, read_cart, read_rules, scan

EXAMPLE = (Path(__file__).resolve().parents[1] / "examples" / "rules.csv").read_text(encoding="utf-8")
BASE = dict(day="2026-12-14", channel="сайт", segment="постоянный", subtotal="2000.00")


class PromotionTest(unittest.TestCase):
    def setUp(self):
        self.rules = read_rules(EXAMPLE)

    def test_exact_threshold_conflicts_and_witness_reproduces_it(self):
        result = quote(self.rules, read_cart(BASE))
        self.assertTrue(result["conflict"])
        self.assertIsNone(result["total"])
        self.assertEqual([row["id"] for row in result["decisions"] if row["decision"] == "Конфликт приоритета"],
                         ["Зима", "Лояльность"])
        finding = next(row for row in scan(self.rules) if row["conflict"])
        self.assertTrue(quote(self.rules, read_cart(finding["witness"]))["conflict"])

    def test_upper_date_and_amount_are_exclusive(self):
        for changed in ({"day": "2026-12-25"}, {"subtotal": "5000.00"}, {"subtotal": "1999.99"}):
            with self.subTest(changed=changed):
                result = quote(self.rules, read_cart({**BASE, **changed}))
                self.assertEqual(result["selected"], "Зима")
                self.assertFalse(result["conflict"])

    def test_rounding_and_amount_cap(self):
        zero = quote(self.rules, read_cart({**BASE, "channel": "магазин", "subtotal": "121.20"}))
        self.assertEqual((zero["discount"], zero["total"]), ("121.20", "0.00"))
        rounded = quote(self.rules, read_cart({**BASE, "channel": "касса", "subtotal": "0.10"}))
        self.assertEqual((rounded["discount"], rounded["total"]), ("0.01", "0.09"))

    def test_disjoint_channel_and_dates_have_no_overlap(self):
        names = {frozenset((item["first"], item["second"])) for item in scan(self.rules)}
        self.assertNotIn(frozenset(("Зима", "Подарочная")), names)
        after = EXAMPLE + "Январь,2027-01-01,2027-02-01,*,*,0,,percent,7,30\n"
        self.assertTrue(all("Январь" not in (item["first"], item["second"])
                            for item in scan(read_rules(after))))

    def test_scan_distinguishes_masked_tie_from_reachable_conflict(self):
        header = EXAMPLE.splitlines()[0]
        shared = header + ("\nA,2026-12-10,2026-12-30,*,*,0,,percent,10,20\n"
                           "B,2026-12-10,2026-12-30,*,*,0,,fixed,9,20\n")
        cover = "C,2026-12-10,2026-12-30,*,*,0,,fixed,10,30\n"
        findings = scan(read_rules(shared + cover))
        self.assertFalse(next(item for item in findings if (item["first"], item["second"]) == ("A", "B"))["conflict"])
        gap = shared + cover.replace("2026-12-30", "2026-12-20")
        findings = scan(read_rules(gap))
        witness = next(item for item in findings if item["conflict"])["witness"]
        self.assertEqual(witness["day"], "2026-12-20")

    def test_invalid_bounds_and_duplicate_id(self):
        with self.assertRaisesRegex(ValueError, "границы"):
            read_rules(EXAMPLE.replace("2000,5000", "2000,1000"))
        with self.assertRaisesRegex(ValueError, "повторяется"):
            read_rules(EXAMPLE + EXAMPLE.splitlines()[1])
        with self.assertRaisesRegex(ValueError, "конкретные"):
            read_cart({**BASE, "segment": "*"})

    def test_history_case_links_and_csv(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            before = create_app(path).test_client()
            self.assertIn("min_total", before.get("/template.csv").get_data(as_text=True))
            self.assertEqual(303, before.post("/reports", data={**BASE, "rules": EXAMPLE, "title": "Акции"}).status_code)
            after = create_app(path).test_client()
            case = after.get("/reports/1?case=0").get_data(as_text=True)
            self.assertIn("Подставить корзину", case)
            self.assertIn('value="2000.00"', case)
            self.assertIn("Конфликт приоритета", after.get("/reports/1/export").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
