from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import create_app
from matching import report

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
EXAMPLE = {key: (EXAMPLES / f"{key}.csv").read_text(encoding="utf-8")
           for key in ("orders", "receipts", "invoices")}


class MatchingTest(unittest.TestCase):
    def test_partial_receipts_price_and_duplicate(self):
        result = report(EXAMPLE)
        self.assertEqual(result["blocking"], 2)
        self.assertEqual({issue["code"] for issue in result["issues"]},
                         {"Цена отличается", "Счёт сверх приёмки", "Повтор строки"})
        cable, mounting, adapter = result["rows"]
        self.assertEqual((cable["ordered"], cable["received"], cable["invoiced"]), ("100", "80", "100"))
        self.assertEqual(mounting["invoiced"], "30")
        self.assertEqual(adapter["status"], "Ожидает приёмку")

    def test_conflicting_duplicates_block_every_implicated_line(self):
        invoices = EXAMPLE["invoices"] + "СЧ-4,2,Север,ЗК-22,3,Адаптер,шт,5,RUB,450\n"
        result = report({**EXAMPLE, "invoices": invoices})
        self.assertEqual([row["invoiced"] for row in result["rows"]], ["100", "0", "0"])
        self.assertEqual([row["status"] for row in result["rows"]], ["Требует проверки"] * 3)
        self.assertEqual(sum(issue["code"] == "Дубль с расхождением" for issue in result["issues"]), 2)

    def test_unknown_reference_and_currency_do_not_change_totals(self):
        invoices = EXAMPLE["invoices"].replace("Кабель,шт,100,RUB", "Кабель,шт,100,USD")
        invoices += "СЧ-11,1,Другой поставщик,ЗК-22,2,Крепление,шт,2,RUB,50\n"
        result = report({**EXAMPLE, "invoices": invoices})
        self.assertEqual(result["rows"][0]["invoiced"], "0")
        self.assertTrue(any("валюта" in issue["detail"] for issue in result["issues"]))
        self.assertTrue(any(issue["code"] == "Нет строки заказа" for issue in result["issues"]))

    def test_exact_decimal_and_partial_invoice(self):
        invoices = EXAMPLE["invoices"].splitlines()[0] + "\nСЧ-12,1,Север,ЗК-22,1,Кабель,шт,60,RUB,120.00\n"
        result = report({**EXAMPLE, "invoices": invoices})
        self.assertEqual(result["issues"], [])
        self.assertEqual([row["status"] for row in result["rows"]],
                         ["Сверено частично", "Ожидает счёт", "Ожидает приёмку"])

    def test_invalid_csv_is_rejected(self):
        for invalid in ("not,csv", EXAMPLE["orders"].replace(",100,", ",-100,")):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "Заказы, строка"):
                    report({**EXAMPLE, "orders": invalid})

    def test_saved_report_and_template(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            before = create_app(path).test_client()
            self.assertIn("unit_price", before.get("/templates/invoices.csv").get_data(as_text=True))
            self.assertEqual(303, before.post("/reports", data={**EXAMPLE, "title": "Сверка за декабрь"}).status_code)
            after = create_app(path).test_client()
            self.assertIn("Сверка за декабрь", after.get("/reports/1").get_data(as_text=True))
            self.assertIn("Счёт сверх приёмки", after.get("/reports/1/export").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
