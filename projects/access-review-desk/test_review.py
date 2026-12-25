import csv
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import create_app
from review import HEADERS, Invalid, reconcile

DEMO = Path(__file__).parent / "demo"


def sources():
    return {name: (DEMO / f"{name}.csv").read_text(encoding="utf-8") for name in HEADERS}


def by_right(data, day="2026-12-25"):
    result = reconcile(data, day)
    return {(row["person"], row["right"]): row for row in result["findings"]}


class ReviewTests(unittest.TestCase):
    def test_role_change_and_all_paths(self):
        rows = by_right(sources())
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows["С-01", "Продажи.Редактирование"]["status"], "extra")
        self.assertEqual(rows["С-01", "Закупки.Заказ"]["status"], "missing")
        shared = rows["С-01", "Склад.Чтение"]
        self.assertEqual(shared["status"], "match")
        self.assertEqual(len(shared["paths"]), 2)
        self.assertIn("Офис", shared["paths"][0])
        self.assertIn("Закупки", shared["paths"][1])

    def test_dates_and_termination(self):
        for day, expected in [("2026-11-30", "extra"), ("2026-12-01", "allowed"),
                              ("2026-12-25", "allowed"), ("2026-12-26", "extra")]:
            rows = by_right(sources(), day)
            self.assertEqual(rows["С-01", "Архив.Чтение"]["status"], expected)
            self.assertEqual(rows["С-02", "Архив.Чтение"]["status"], "extra")

    def test_unknown_sources_do_not_imply_missing_rights(self):
        data = sources()
        data["grants"] += "С-04,право,Склад.Чтение\n"
        rows = by_right(data)
        self.assertEqual(rows["С-03", "Продажи.Редактирование"]["status"], "uncertain")
        self.assertEqual(rows["С-03", "СтараяГруппа"]["status"], "unknown")
        self.assertEqual(rows["С-04", "Склад.Чтение"]["status"], "unknown")

    def test_invalid_inputs(self):
        for file, line, expected in [
            ("groups", "Склад,группа,Офис\n", "Цикл групп"),
            ("groups", "Склад,группа,Неизвестная\n", "Вложенная группа"),
            ("grants", "С-01,группа,Офис\n", "Повтор записи"),
            ("employees", "С-01,работает,Закупщик\n", "Повтор записи"),
            ("exceptions", "С-01,Склад.Чтение,2026-12-03,2026-12-02\n", "позже"),
        ]:
            with self.subTest(file=file, line=line):
                data = sources()
                data[file] += line
                with self.assertRaisesRegex(Invalid, expected):
                    reconcile(data, "2026-12-25")

    def test_direct_and_group_right_are_one_record(self):
        data = sources()
        data["grants"] += "С-01,право,Склад.Чтение\n"
        data["grants"] = "\ufeff" + data["grants"].replace(",", ";")
        self.assertEqual(len(by_right(data)["С-01", "Склад.Чтение"]["paths"]), 3)

    def test_http_history_decision_conflict_export_and_restart(self):
        with TemporaryDirectory() as directory:
            directory = Path(directory)
            client = create_app(directory).test_client()
            data = {**sources(), "title": "Свой отчёт", "day": "2026-12-25"}
            invalid = {**data, "groups": data["groups"] + "Склад,группа,Офис\n"}
            self.assertEqual(client.post("/reviews", data=invalid).status_code, 422)
            saved = client.post("/reviews", data=data)
            self.assertEqual(saved.location, "/reviews/1")
            row = by_right(data)["С-01", "Продажи.Редактирование"]
            path = saved.location + "/items/" + str(row["id"])
            decision = {"decision": "confirm", "comment": "=Проверено", "revision": "0"}
            self.assertEqual(client.post(path, data=decision).status_code, 303)
            self.assertEqual(client.post(path, data=decision).status_code, 409)
            client = create_app(directory).test_client()
            self.assertIn("Свой отчёт", client.get("/").text)
            self.assertIn("=Проверено", client.get(path).text)
            result = client.get(saved.location + "/export.csv").data.decode("utf-8-sig")
            rows = list(csv.DictReader(StringIO(result), delimiter=";"))
            self.assertEqual(len(rows), 5)
            reviewed, = [row for row in rows if row["Решение"] == "Согласовано"]
            self.assertEqual(reviewed["Комментарий"], "'=Проверено")
            self.assertIn("Закупщик", client.get(saved.location + "/edit").text)


if __name__ == "__main__":
    unittest.main()
