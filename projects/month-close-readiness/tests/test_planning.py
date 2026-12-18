from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import create_app
from planning import forecast

EXAMPLE = (Path(__file__).resolve().parents[1] / "examples" / "tasks.csv").read_text(encoding="utf-8")
SNAPSHOT = "2026-12-30T10:00:00+03:00"
TARGET = "2026-12-30T12:30:00+03:00"


class ForecastTest(unittest.TestCase):
    def test_equal_critical_paths_and_blockers(self):
        plan = forecast(EXAMPLE, SNAPSHOT, TARGET)
        items = {row["id"]: row for row in plan["rows"]}
        self.assertEqual((plan["margin"], plan["finish"]), (-30, "2026-12-30T10:00:00+00:00"))
        self.assertEqual({key for key, row in items.items() if row["critical"]}, {"B", "C", "D"})
        self.assertEqual(items["D"]["critical_from"], ["B", "C"])
        self.assertEqual(items["D"]["state"], "Заблокировано")
        self.assertEqual(len(items["D"]["blockers"]), 2)
        self.assertEqual(items["E"]["slack"], 135)

    def test_target_changes_margin_without_moving_forecast(self):
        before = forecast(EXAMPLE, SNAPSHOT, TARGET)
        after = forecast(EXAMPLE, "2026-12-30T07:00:00Z", "2026-12-30T10:15:00Z")
        self.assertEqual(before["finish"], after["finish"])
        self.assertEqual(after["margin"], 15)
        self.assertTrue(after["within_target"])

    def test_cycle_and_missing_prerequisite(self):
        cycle = EXAMPLE.replace("120,A,\nD,", "120,D,\nD,")
        with self.assertRaisesRegex(ValueError, "Цикл.*[CD]"):
            forecast(cycle, SNAPSHOT, TARGET)
        unknown = EXAMPLE.replace("B|C", "B|X")
        with self.assertRaisesRegex(ValueError, "отсутствует зависимость «X»"):
            forecast(unknown, SNAPSHOT, TARGET)

    def test_invalid_factual_timeline(self):
        early = EXAMPLE.replace("todo,120,A,", "done,0,A,2026-12-30T08:30:00+03:00")
        with self.assertRaisesRegex(ValueError, "раньше зависимости"):
            forecast(early, SNAPSHOT, TARGET)
        late = EXAMPLE.replace("T09:00:00", "T10:00:01")
        with self.assertRaisesRegex(ValueError, "позже времени снимка"):
            forecast(late, SNAPSHOT, TARGET)
        premature = EXAMPLE.replace("todo,60,B|C,", "doing,60,B|C,")
        with self.assertRaisesRegex(ValueError, "ещё открыта"):
            forecast(premature, SNAPSHOT, TARGET)

    def test_completed_plan_uses_last_fact_and_has_no_critical_tasks(self):
        only_done = "\n".join(EXAMPLE.splitlines()[:2])
        result = forecast(only_done, SNAPSHOT, TARGET)
        self.assertEqual(result["finish"], "2026-12-30T06:00:00+00:00")
        self.assertEqual((result["critical"], result["blocked"]), (0, 0))

    def test_persistence_csv_and_template(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            before = create_app(path).test_client()
            self.assertIn("depends_on", before.get("/template.csv").get_data(as_text=True))
            self.assertEqual(303, before.post("/reports", data=dict(
                tasks=EXAMPLE, snapshot=SNAPSHOT, target=TARGET, title="Проверка")).status_code)
            after = create_app(path).test_client()
            self.assertIn("Критические предшественники", after.get("/reports/1").get_data(as_text=True))
            exported = after.get("/reports/1/export").get_data(as_text=True)
            self.assertIn("B | C", exported)
            self.assertIn("2026-12-30T10:00:00+00:00;-30", exported)


if __name__ == "__main__":
    unittest.main()
