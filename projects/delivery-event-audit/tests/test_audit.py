from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import create_app
from audit import analyze

ROOT = Path(__file__).resolve().parents[1] / "examples"
EXAMPLE = {key: (ROOT / f"{key}.csv").read_text(encoding="utf-8")
           for key in ("orders", "events", "mapping")}
CUTOFF = "2026-12-12T12:00:00+03:00"


class AuditTest(unittest.TestCase):
    def test_examples_are_reproducible_across_offsets_and_cutoff(self):
        result = analyze(EXAMPLE, CUTOFF)
        self.assertEqual([row["reconstructed"] for row in result["rows"]], ["Доставлено", "Создано"])
        self.assertEqual(result["cutoff"], "2026-12-12T09:00:00+00:00")
        self.assertEqual(result["excluded"], 1)
        self.assertEqual({issue["name"] for issue in result["issues"]}, {
            "Повтор события", "Позднее получение", "Пропущены этапы", "Недопустимый переход",
            "Статусы расходятся", "Нет пригодных событий",
        })
        extended = analyze(EXAMPLE, "2026-12-12T12:20:00+03:00")
        self.assertEqual(extended["rows"][1]["reconstructed"], "Принято перевозчиком")
        self.assertEqual(extended["excluded"], 0)

    def test_conflict_id_is_excluded_from_all_affected_shipments(self):
        extra = "Север,TR-42,1,IN_TRANSIT,2026-12-12T08:00:00+03:00,2026-12-12T08:05:00+03:00\n"
        result = analyze({**EXAMPLE, "events": EXAMPLE["events"] + extra}, CUTOFF)
        self.assertEqual({i["tracking"] for i in result["issues"] if i["name"] == "Конфликт версий события"},
                         {"TR-41", "TR-42"})
        self.assertEqual(sum(event["decision"] == "Конфликт ID" for event in result["trace"]), 2)

    def test_simultaneous_different_statuses_do_not_set_state(self):
        head = EXAMPLE["events"].splitlines()[0]
        events = head + "\n" + "\n".join(
            f"Север,TR-41,{event_id},{code},2026-12-12T08:00:00Z,2026-12-12T08:01:00Z"
            for event_id, code in (("x", "ACCEPTED"), ("y", "DELIVERED")))
        result = analyze({**EXAMPLE, "events": events}, CUTOFF)
        self.assertEqual(result["rows"][0]["reconstructed"], "Создано")
        self.assertEqual([e["decision"] for e in result["trace"]], ["Порядок не определён"] * 2)

    def test_unknown_event_and_orphan_are_audited(self):
        events = EXAMPLE["events"].replace("WAREHOUSE", "UNKNOWN").replace("Север,TR-41,2,", "Юг,TR-41,2,")
        result = analyze({**EXAMPLE, "events": events}, CUTOFF)
        names = {issue["name"] for issue in result["issues"]}
        self.assertTrue({"Отправление не найдено", "Неизвестный код"} <= names)

    def test_invalid_export_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "с часовым поясом"):
            analyze(EXAMPLE, "2026-12-12T12:00:00")
        too_early = EXAMPLE["events"].replace("2026-12-12T08:05:00+03:00", "2026-12-12T07:05:00+03:00")
        with self.assertRaisesRegex(ValueError, "получено раньше"):
            analyze({**EXAMPLE, "events": too_early}, CUTOFF)

    def test_persistence_csv_and_template(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            before = create_app(path).test_client()
            template = before.get("/templates/events.csv")
            self.assertIn("received_at", template.get_data(as_text=True))
            self.assertEqual(303, before.post("/reports", data={**EXAMPLE, "cutoff": CUTOFF, "title": "Сверка"}).status_code)
            after = create_app(path).test_client()
            self.assertIn("Сверка", after.get("/reports/1").get_data(as_text=True))
            self.assertIn("Позднее получение", after.get("/reports/1/export").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
