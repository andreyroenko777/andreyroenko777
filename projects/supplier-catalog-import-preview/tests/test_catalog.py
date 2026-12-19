from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import create_app
from catalog import compare

ROOT = Path(__file__).resolve().parents[1] / "examples"
CURRENT = (ROOT / "current.csv").read_text(encoding="utf-8")
PROPOSED = (ROOT / "proposed.csv").read_text(encoding="utf-8")
HEADER = CURRENT.splitlines()[0]


def rows(report):
    return {row["sku"]: row for row in report["rows"]}


class CatalogTest(unittest.TestCase):
    def test_examples_identify_updates_conflict_and_absence(self):
        report = compare(CURRENT, PROPOSED)
        self.assertEqual(list(report["counts"].values()), [1, 1, 1, 2, 1])
        result = rows(report)
        self.assertEqual(result["001"]["changes"], [
            dict(field="Категория", before="Электрика", after="Кабели"),
            dict(field="Цена", before="120.00", after="125.00"),
        ])
        self.assertIn("Совпадающих строк · 2", result["002"]["note"])
        self.assertEqual(result["003"]["status"], "Вне выгрузки")
        self.assertEqual(result["005"]["status"], result["006"]["status"])

    def test_second_collision_appears_after_blocked_update_reverts(self):
        source = "\n".join((HEADER,
            "Вектор,001,Провод,Электрика,00000002,120",
            "Вектор,003,Корпус,Монтаж,00000001,450"))
        result = rows(compare(CURRENT, source))
        self.assertEqual(result["001"]["status"], "Требует проверки")
        self.assertIn("00000002", result["001"]["note"])
        self.assertEqual(result["003"]["status"], "Требует проверки")
        self.assertIn("00000001", result["003"]["note"])

    def test_swap_and_row_order(self):
        entries = [
            "Вектор,001,Провод,Электрика,00000002,120",
            "Вектор,002,Крепление,Монтаж,00000001,50",
            "Вектор,1,Втулка,Монтаж,10000000,60",
        ]
        for sequence in (entries, entries[::-1]):
            actual = rows(compare(CURRENT, "\n".join((HEADER, *sequence))))
            self.assertEqual([actual[key]["status"] for key in ("001", "002", "1")],
                             ["Изменение", "Изменение", "Добавление"])

    def test_one_invalid_variant_prevents_acceptance_and_error_rows_stay_visible(self):
        amendments = PROPOSED + "\nВектор,001,Провод,,00000001,125\nВектор,,Корпус,Монтаж,,10\n"
        result = rows(compare(CURRENT, amendments))
        self.assertEqual(result["001"]["status"], "Требует проверки")
        self.assertEqual(result["—"]["status"], "Требует проверки")
        self.assertIn("название и категорию", result["001"]["note"])

    def test_bad_baseline_and_empty_upload(self):
        with self.assertRaisesRegex(ValueError, "повтор штрихкода"):
            compare(CURRENT.replace("00000002", "00000001"), PROPOSED)
        with self.assertRaisesRegex(ValueError, "Заголовок"):
            compare(CURRENT, "sku,price\n7,50")
        self.assertEqual(compare(HEADER, HEADER)["rows"], [])

    def test_report_export_filter_and_persistence(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            before = create_app(path).test_client()
            self.assertEqual(303, before.post("/reports", data=dict(
                current=CURRENT, proposed=PROPOSED, title="Проверка")).status_code)
            after = create_app(path).test_client()
            body = after.get("/reports/1", query_string={"status": "Требует проверки"}).get_data(as_text=True)
            self.assertIn("Вектор · 005", body)
            self.assertNotIn("Вектор · 004", body)
            exported = after.get("/reports/1/export").get_data(as_text=True)
            self.assertIn("Вектор;001;2;Изменение;Цена;120.00;125.00", exported)


if __name__ == "__main__":
    unittest.main()
