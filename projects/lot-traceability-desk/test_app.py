"""Приёмочные проверки складского журнала и карантина."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from app import create_app
from events import Conflict, HEADER, RuleError
from store import Store

BASE = Path(__file__).parent
DEMO = (BASE / "demo" / "events.csv").read_bytes()
PASSWORD = "local-test-password"
COLUMNS = ",".join(HEADER) + "\n"
LATE_SHIP = "E-008,2026-12-02T10:00:00Z,отгрузка,КРЕПЁЖ-35,1,П-300,ЮГ,,,ЗАКАЗ-999\n"
TRANSFER = "E-008,2026-12-02T10:00:00Z,перемещение,КРЕПЁЖ-35,2,П-300,ЮГ,П-300,СЕВЕР,МАРШРУТ-2\n"


class WarehouseTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.warehouse = Store(self.directory / "warehouse.sqlite3")
        self.warehouse.set_account("warehouse", PASSWORD, "warehouse")
        self.warehouse.set_account("quality", PASSWORD, "quality")

    @staticmethod
    def csv(rows):
        return (COLUMNS + rows).encode("utf-8")

    def complete_all(self, incident):
        for task in self.warehouse.incident(incident)[2]:
            self.warehouse.complete_task(incident, task["event_id"], "Склад подтвердил наличие", "quality")

    def test_graph_deduplicates_split_merge_and_finds_origins(self):
        self.assertEqual(self.warehouse.ingest(DEMO, "warehouse"), (7, 0))
        self.assertEqual(self.warehouse.ingest(DEMO, "warehouse"), (0, 7))
        lots, edges, stock, shipments, _ = self.warehouse.trace("П-100", "forward")
        self.assertEqual({row["lot"] for row in lots}, {"П-100", "П-101", "П-102", "П-300"})
        self.assertEqual(len(edges), 4)
        self.assertEqual([(row["id"], row["quantity"]) for row in shipments], [("E-006", 6)])
        self.assertEqual({(row["location"], row["quantity"]) for row in stock if row["lot"] == "П-300"}, {("СЕВЕР", 10), ("ЮГ", 4)})
        origins = self.warehouse.shipment_origins("ЗАКАЗ-955")
        self.assertEqual({(row["shipped_lot"], row["origin"]) for row in origins},
                         {("П-101", "П-100"), ("П-300", "П-100"), ("П-300", "П-200")})

    def test_bad_stock_rolls_back_whole_batch(self):
        self.warehouse.ingest(DEMO, "warehouse")
        impossible = "E-009,2026-12-02T11:00:00Z,отгрузка,КРЕПЁЖ-35,9,П-300,ЮГ,,,ЗАКАЗ-998\n"
        with self.assertRaisesRegex(Conflict, "нужно 9, доступно 2".capitalize()):
            self.warehouse.ingest(self.csv(TRANSFER + impossible), "warehouse")
        self.assertEqual(self.warehouse.home()[0]["events"], 7)
        self.assertEqual(self.warehouse.ingest(self.csv(TRANSFER), "warehouse"), (1, 0))
        chronological = LATE_SHIP.replace("E-008", "E-000")
        with self.assertRaisesRegex(Conflict, "раньше последней"):
            self.warehouse.ingest(self.csv(chronological), "warehouse")

    def test_repack_cannot_use_its_own_output_or_post_changed_event(self):
        self.warehouse.ingest(DEMO, "warehouse")
        repack = "E-008,2026-12-02T10:00:00Z,переупаковка,КРЕПЁЖ-35,1,П-999,ЮГ,П-999,ЮГ,СМЕНА-20\n"
        with self.assertRaises(Conflict):
            self.warehouse.ingest(self.csv(repack), "warehouse")
        with self.assertRaisesRegex(Conflict, "другим содержимым"):
            self.warehouse.ingest(DEMO.replace("ПРИЁМКА-83".encode(), "ПРИЁМКА-85".encode()), "warehouse")
        with self.assertRaisesRegex(RuleError, "маршрут"):
            self.warehouse.ingest(self.csv(TRANSFER + TRANSFER), "warehouse")

    def test_hold_applies_to_warehouse_and_releases_per_incident(self):
        self.warehouse.ingest(DEMO, "warehouse")
        first = self.warehouse.open_incident("П-100", "Повторная проверка крепежа", "quality")
        second = self.warehouse.open_incident("П-300", "Проверка переупаковки", "quality")
        for operation in (LATE_SHIP, LATE_SHIP.replace(
                "отгрузка,КРЕПЁЖ-35,1,П-300,ЮГ,,,ЗАКАЗ-999", "переупаковка,КРЕПЁЖ-35,1,П-300,ЮГ,НОВАЯ,ЮГ,АКТ-1")):
            with self.assertRaisesRegex(Conflict, "в карантине"):
                self.warehouse.ingest(self.csv(operation), "warehouse")
        self.assertEqual(self.warehouse.ingest(self.csv(TRANSFER), "warehouse"), (1, 0))
        with self.assertRaisesRegex(Conflict, "всех отгрузок"):
            self.warehouse.close_incident(first, "Повторная проверка пройдена", "quality")
        self.complete_all(first)
        self.warehouse.close_incident(first, "Повторная проверка пройдена", "quality")
        self.assertEqual([row["id"] for row in self.warehouse.trace("П-300", "forward")[4]], [second])
        self.complete_all(second)
        self.warehouse.close_incident(second, "Переупаковка подтверждена", "quality")
        self.assertEqual(self.warehouse.trace("П-300", "forward")[4], [])

    def test_race_between_shipment_and_incident_is_consistent(self):
        self.warehouse.ingest(DEMO, "warehouse")
        start = Barrier(2)

        def shipment():
            start.wait(timeout=4)
            try:
                self.warehouse.ingest(self.csv(LATE_SHIP), "warehouse")
                return True
            except Conflict:
                return False

        def open_incident():
            start.wait(timeout=4)
            return self.warehouse.open_incident("П-300", "Дефект", "quality")

        with ThreadPoolExecutor(max_workers=2) as pool:
            future_ship = pool.submit(shipment)
            future_incident = pool.submit(open_incident)
            tasks = self.warehouse.incident(future_incident.result())[2]
            self.assertEqual("E-008" in {row["event_id"] for row in tasks}, future_ship.result())

    def test_backup_restores_inventory_and_audit(self):
        self.warehouse.ingest(DEMO, "warehouse")
        incident = self.warehouse.open_incident("П-100", "Проверка", "quality")
        self.complete_all(incident)
        backup = self.directory / "backup.sqlite3"
        self.warehouse.backup(backup)
        restored = Store(backup)
        self.assertEqual(restored.home()[0]["events"], 7)
        self.assertEqual(restored.incident(incident)[2][0]["result"], "Склад подтвердил наличие")
        self.assertEqual(restored.account("quality")["role"], "quality")

    def test_http_permissions_csrf_exports_and_revision(self):
        app = create_app(self.directory)
        worker = app.test_client()
        controller = app.test_client()

        def csrf(response):
            return re.search(r'name="csrf" value="([^"]+)"', response.text).group(1)

        def login(client, username):
            token = csrf(client.get("/login"))
            response = client.post("/login", data={"username": username, "password": PASSWORD, "csrf": token})
            self.assertEqual(response.status_code, 303)
            return csrf(client.get("/"))

        self.assertEqual(worker.get("/").status_code, 303)
        worker_csrf = login(worker, "warehouse")
        controller_csrf = login(controller, "quality")
        self.assertEqual(worker.post("/import").status_code, 403)
        self.assertEqual(worker.post("/import", data={"csrf": worker_csrf,
                         "events": (BytesIO(DEMO), "sample.csv")}).status_code, 303)
        self.assertEqual(controller.post("/import", data={"csrf": controller_csrf, "demo": "1"}).status_code, 403)
        args = {"lot": "П-100", "reason": "Повреждение"}
        self.assertEqual(worker.post("/incidents", data={**args, "csrf": worker_csrf}).status_code, 403)
        response = controller.post("/incidents", data={**args, "csrf": controller_csrf})
        self.assertEqual(response.status_code, 303)
        self.assertIn("Карантин открыт", controller.get(response.location).text)
        self.assertIn("ЗАКАЗ-955", controller.get(response.location + "/shipments.csv").text)
        self.assertIn("ЗАКАЗ-955", worker.get("/movements?kind=shipment&export=1").text)
        self.assertNotIn("ПРИЁМКА-83", worker.get("/movements?kind=shipment&export=1").text)
        self.warehouse.set_account("warehouse", "another-test-password", "warehouse")
        self.assertEqual(worker.get("/").status_code, 303)


if __name__ == "__main__":
    unittest.main()
