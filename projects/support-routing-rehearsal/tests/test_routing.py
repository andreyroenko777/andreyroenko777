from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import create_app
from inputs import parse_config
from routing import due_at, simulate

ROOT = Path(__file__).resolve().parents[1] / "examples"
CONFIG = (ROOT / "config.json").read_text(encoding="utf-8")
TICKETS = (ROOT / "tickets.csv").read_text(encoding="utf-8")


class RoutingTest(unittest.TestCase):
    def test_batch_is_deterministic_and_accounts_for_queue_capacity(self):
        result = simulate(CONFIG, TICKETS)
        rows = result["rows"]
        self.assertEqual([row["id"] for row in rows], ["T-01", "T-02", "T-03", "T-04", "T-05"])
        self.assertEqual((result["assigned"], result["fallback"]), (2, 1))
        self.assertEqual([row["status"] for row in rows],
                         ["Назначено", "Резервная очередь", "Очередь заполнена",
                          "Конфликт правил", "Правило не найдено"])
        self.assertEqual([queue["after"] for queue in result["queues"]], [0, 0])

    def test_deadlines_include_breaks_and_closed_days(self):
        first, second = simulate(CONFIG, TICKETS)["rows"][:2]
        self.assertEqual(first["due_local"], "2026-12-15T13:20:00+03:00")
        self.assertEqual(second["due_local"], "2026-12-17T09:20:00+03:00")

    def test_exact_end_weekend_and_date_override(self):
        queues, _ = parse_config(CONFIG)
        queue = queues["Возвраты"]
        friday = datetime.fromisoformat("2026-12-18T17:30:00+03:00")
        self.assertEqual(due_at(friday, queue, 30).isoformat(), "2026-12-18T18:00:00+03:00")
        self.assertEqual(due_at(friday, queue, 31).isoformat(), "2026-12-21T09:01:00+03:00")
        data = json.loads(CONFIG)
        data["queues"]["Возвраты"]["exceptions"]["2026-12-19"] = [["12:00", "14:00"]]
        queue = parse_config(json.dumps(data))[0]["Возвраты"]
        self.assertEqual(due_at(friday, queue, 31).isoformat(), "2026-12-19T12:01:00+03:00")

    def test_invalid_quota_overlapping_hours_and_duplicate_tickets(self):
        config = json.loads(CONFIG)
        config["queues"]["Общая"]["occupied"] = 20
        with self.assertRaisesRegex(ValueError, "Очередь «Общая»"):
            parse_config(json.dumps(config))
        config = json.loads(CONFIG)
        config["queues"]["Общая"]["week"]["thu"] = [["09:00", "13:00"], ["12:00", "14:00"]]
        with self.assertRaisesRegex(ValueError, "пересекаются"):
            parse_config(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "уникальным"):
            simulate(CONFIG, TICKETS + TICKETS.splitlines()[1])

    def test_fallback_uses_its_own_offset(self):
        config = json.loads(CONFIG)
        config["queues"]["Общая"]["utc_offset"] = "+05:00"
        _, alternate = simulate(json.dumps(config), TICKETS)["rows"][:2]
        self.assertEqual(alternate["due_local"], "2026-12-17T09:30:00+05:00")
        self.assertEqual(alternate["due_utc"], "2026-12-17T04:30:00+00:00")

    def test_persistence_csv_and_templates(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            before = create_app(path).test_client()
            self.assertIn("received_at", before.get("/templates/tickets.csv").get_data(as_text=True))
            self.assertTrue(before.get("/templates/config.json").get_json()["queues"])
            self.assertEqual(303, before.post("/reports", data=dict(
                config=CONFIG, tickets=TICKETS, title="Проверка")).status_code)
            after = create_app(path).test_client()
            self.assertIn("Резервная очередь", after.get("/reports/1").get_data(as_text=True))
            self.assertIn("2026-12-17T06:20:00+00:00", after.get("/reports/1/export").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
