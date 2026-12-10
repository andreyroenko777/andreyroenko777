from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import create_app
from inputs import Lesson, parse_input
from optimizer import optimize

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
EXAMPLE = {key: (EXAMPLES / f"{key}.csv").read_text(encoding="utf-8")
           for key in ("rooms", "lessons", "closures")}


def lesson(key, rooms, start=540, *, granularity=60, size=6, teacher=None, group=None, locked=False):
    return Lesson(key, key, teacher or key, group or key, size, rooms[0], start,
                  granularity, tuple(rooms), (start,), locked)


class SchedulerTest(unittest.TestCase):
    def test_examples(self):
        plan = optimize(*parse_input(**{f"{key}_csv": text for key, text in EXAMPLE.items()}))
        self.assertEqual((plan["missing"], plan["moved"], plan["shift"]), (0, 1, 90))
        self.assertEqual(plan["rows"][0]["new_room"], "Лаборатория")
        self.assertTrue(plan["optimal"])

    def test_search_improves_greedy_and_detects_limit(self):
        rooms = {"R": 10, "S": 10, "T": 10}
        lessons = [lesson("A", ("R", "S")), lesson("B", ("R", "T")), lesson("C", ("R", "T"))]
        draft = optimize(rooms, lessons, [], max_nodes=0)
        self.assertEqual(draft["missing"], 1)
        self.assertFalse(draft["optimal"])
        best = optimize(rooms, lessons, [])
        self.assertEqual((best["missing"], best["moved"], best["shift"]), (0, 2, 0))
        self.assertTrue(best["optimal"])
        self.assertEqual(best["rows"][0]["new_room"], "S")

    def test_end_to_start_is_allowed_and_groups_cannot_overlap(self):
        rooms = {"R": 10, "S": 10}
        anchors = [lesson("A", ("R",), group="G", locked=True),
                   lesson("B", ("R",), start=600, group="G", locked=True)]
        plan = optimize(rooms, anchors + [lesson("C", ("S",), group="G")], [])
        self.assertTrue(plan["optimal"])
        self.assertEqual(plan["missing"], 1)
        self.assertIn("У группы занятие", plan["rows"][1]["note"])

    def test_locked_conflict_and_capacity(self):
        with self.assertRaisesRegex(ValueError, "Закреплённое"):
            optimize({"R": 12}, [lesson("A", ("R",), locked=True), lesson("B", ("R",), locked=True)], [])
        plan = optimize({"R": 5}, [lesson("A", ("R",), size=7)], [])
        self.assertEqual(plan["missing"], 1)
        self.assertIn("Не хватает мест", plan["rows"][0]["note"])

    def test_without_incident_and_validation(self):
        data = (EXAMPLE["rooms"], EXAMPLE["lessons"], "")
        self.assertEqual(optimize(*parse_input(*data))["moved"], 0)
        with self.assertRaisesRegex(ValueError, "известный кабинет"):
            parse_input(*data[:2], "kind,resource,start,end\nroom,999,14:50,17:00")

    def test_persistence_csv_and_bad_input(self):
        with TemporaryDirectory() as temp:
            place = Path(temp)
            echoed = create_app(place).test_client()
            invalid = echoed.post("/reports", data={**EXAMPLE, "title": "Проверка", "rooms": "ошибка"})
            self.assertEqual(invalid.status_code, 422)
            self.assertIn("ошибка", invalid.get_data(as_text=True))
            self.assertEqual(echoed.post("/reports", data={**EXAMPLE, "title": "Проверка"}).status_code, 303)
            reopened = create_app(place).test_client()
            self.assertIn("Проверка", reopened.get("/reports/1").get_data(as_text=True))
            self.assertIn("Лаборатория", reopened.get("/reports/1/export").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
