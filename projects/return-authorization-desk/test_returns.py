from concurrent.futures import ThreadPoolExecutor
import csv
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from app import create_app
from returns import Conflict, Ledger, RuleError

DEMO = (Path(__file__).parent / "demo" / "shipments.csv").read_bytes()
ORDER = "ЗК-1042"
HEADER = "order_id,line_id,sku,shipped,external_returned\n"


class ReturnTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.ledger = Ledger(self.directory / "returns.sqlite3")
        self.ledger.import_shipments(DEMO)

    def case(self, **amounts):
        return self.ledger.new_request(ORDER, "Возврат деталей", amounts)

    def balances(self):
        return {row["line_id"]: row["available"] for row in self.ledger.dashboard(ORDER, "")[2]}

    def test_only_one_concurrent_approval_gets_reservation(self):
        ids = [self.case(**{"01": 3}), self.case(**{"01": 3})]
        barrier = Barrier(2)

        def approve(case_id):
            barrier.wait(timeout=3)
            try:
                self.ledger.transition(case_id, "approve")
                return "approved"
            except Conflict:
                return "pending"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(approve, ids))

        self.assertCountEqual(outcomes, ["approved", "pending"])
        self.assertEqual(self.balances(), {"01": 1, "02": 2, "03": 3})
        self.assertEqual(sum(len(self.ledger.details(item)[2]) for item in ids), 3)

    def test_multiline_approval_is_atomic(self):
        first = self.case(**{"01": 4})
        self.ledger.transition(first, "approve")
        second = self.case(**{"01": 1, "02": 2})
        with self.assertRaisesRegex(Conflict, "01.*доступно 0"):
            self.ledger.transition(second, "approve")
        self.assertEqual(self.balances()["02"], 2)
        case, _, history = self.ledger.details(second)
        self.assertEqual((case["status"], len(history)), ("pending", 1))

    def test_partial_receipt_and_cancel_release_correct_quantity(self):
        first = self.case(**{"01": 3, "02": 1})
        self.ledger.transition(first, "approve")
        self.assertEqual(self.balances(), {"01": 1, "02": 1, "03": 3})
        for invalid in ({"01": "4", "02": "0"}, {"01": "0", "02": "0"}, {"01": "2"}):
            with self.assertRaises(RuleError):
                self.ledger.transition(first, "receive", amounts=invalid)
        self.ledger.transition(first, "receive", amounts={"01": "2", "02": "0"})
        self.assertEqual(self.balances(), {"01": 2, "02": 2, "03": 3})
        with self.assertRaises(Conflict):
            self.ledger.transition(first, "receive", amounts={"01": "2", "02": "0"})
        second = self.case(**{"01": 1})
        self.ledger.transition(second, "approve")
        self.ledger.transition(second, "cancel", note="Клиент передумал")
        self.assertEqual(self.balances()["01"], 2)
        with self.assertRaises(Conflict):
            self.ledger.transition(second, "cancel", note="Повтор")
        self.assertEqual(len(self.ledger.details(first)[2]), 3)

    def test_import_mismatch_rolls_back_earlier_row(self):
        raw = HEADER + "TEST,01,PART,2,0\nЗК-1042,01,КЛИПСА-6,9,1"
        with self.assertRaisesRegex(Conflict, "Строка 3"):
            self.ledger.import_shipments(raw.encode())
        self.assertEqual(self.ledger.dashboard("TEST", "")[2], [])
        self.assertEqual(self.ledger.import_shipments(DEMO), (0, 4))
        for rows in ("A,01,PART,1,2\n", "A,01,PART,2,0\nA,01,PART,2,0\n"):
            with self.assertRaises(RuleError):
                self.ledger.import_shipments((HEADER + rows).encode())

    def test_reject_requires_reason_and_keeps_limit(self):
        case_id = self.case(**{"01": 3})
        with self.assertRaises(RuleError):
            self.ledger.transition(case_id, "reject", note=" ")
        self.ledger.transition(case_id, "reject", note="Не подтверждена причина")
        self.assertEqual(self.balances()["01"], 4)
        self.assertEqual(self.ledger.details(case_id)[2][-1]["note"], "Не подтверждена причина")

    def test_http_create_and_disputed_receive_then_restart(self):
        client = create_app(self.directory).test_client()
        upload = client.post("/import", data={"shipments":
                             (BytesIO((HEADER + "NEW,001,PART,3,1\n").encode()), "shipments.csv")})
        self.assertEqual(upload.status_code, 303)
        response = client.post("/requests", data={"order": "NEW", "quantity.001": "2", "reason": "Проверка"})
        self.assertEqual(response.status_code, 303)
        path = response.location.split("?")[0]
        self.assertEqual(client.post(path + "/approve").status_code, 303)
        self.assertEqual(client.post(path + "/receive", data={"quantity.001": "3"}).status_code, 422)
        self.assertEqual(client.post(path + "/receive", data={"quantity.001": "1", "note": "Принята одна"}).status_code, 303)
        client = create_app(self.directory).test_client()
        self.assertIn("Принята одна", client.get(path).text)
        file = client.get("/registry.csv").data.decode("utf-8-sig")
        row, = csv.DictReader(StringIO(file), delimiter=";")
        self.assertEqual((row["Строка"], row["Статус"], row["Принято"], row["Доступно сейчас"]),
                         ("001", "Принята", "1", "1"))


if __name__ == "__main__":
    unittest.main()
