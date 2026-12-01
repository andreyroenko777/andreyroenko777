from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pantry import (Conflict, Invalid, add_lot, add_meal, cook, database, initialize,
                    reschedule, seed, view)


TODAY = "2026-12-01"
TOMORROW = "2026-12-02"


class PantryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "pantry.sqlite3"
        initialize(self.path)

    def test_expiry_and_shortages(self):
        with database(self.path, write=True) as db:
            seed(db, TODAY)
            report = view(db, TODAY)
        first, second = report["meals"]
        rice = next(item for item in first["allocation"] if item["name"] == "Рис")
        self.assertEqual([(lot["qty"], lot["expires"]) for lot in rice["used"]], [(150, TODAY)])
        self.assertEqual(second["allocation"][0]["missing"], 50)
        self.assertEqual(report["shopping"], [{"name": "Рис", "unit": "g", "qty": 50}])
        self.assertEqual(sum(lot["qty"] for lot in report["lots"] if lot["name"] == "Рис"), 500)

    def test_concurrent_confirmation_only_consumes_once(self):
        with database(self.path, write=True) as db:
            seed(db, TODAY)
            meal = view(db, TODAY)["meals"][0]["id"]

        def confirm(_):
            with database(self.path, write=True) as db:
                return cook(db, meal, TODAY)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(confirm, range(2)), [True, False])
        with database(self.path) as db:
            report = view(db, TODAY)
        self.assertEqual(report["meals"][0]["status"], "cooked")
        self.assertEqual([lot["qty"] for lot in report["lots"] if lot["name"] == "Рис"], [50, 300])

    def test_missing_ingredient_does_not_consume_other_ingredients(self):
        with database(self.path, write=True) as db:
            add_lot(db, {"name": "Овёс", "unit": "g", "qty": 100})
            add_lot(db, {"name": "Яблоко", "unit": "pcs", "qty": 0})
            ids = {row["name"]: row["id"] for row in view(db, TODAY)["products"]}
            meal = add_meal(db, {"name": "Завтрак", "day": TODAY, "ingredients": [
                {"product_id": ids["Овёс"], "qty": 40}, {"product_id": ids["Яблоко"], "qty": 1},
            ]}, TODAY)
        with self.assertRaises(Conflict), database(self.path, write=True) as db:
            cook(db, meal, TODAY)
        with database(self.path) as db:
            report = view(db, TODAY)
            self.assertEqual(report["lots"][0]["qty"], 100)
            self.assertEqual(report["meals"][0]["status"], "planned")
            self.assertEqual(report["shopping"], [{"name": "Яблоко", "unit": "pcs", "qty": 1}])

    def test_new_date_changes_allocation(self):
        with database(self.path, write=True) as db:
            seed(db, TODAY)
            report = view(db, TODAY)
            reschedule(db, report["meals"][0]["id"], TOMORROW, TODAY)
            report = view(db, TODAY)
        self.assertEqual(report["shopping"], [{"name": "Рис", "unit": "g", "qty": 200}])

    def test_product_units_and_input(self):
        with database(self.path, write=True) as db:
            add_lot(db, {"name": "Мука", "unit": "g", "qty": 10})
            with self.assertRaises(Invalid):
                add_lot(db, {"name": "  мука  ", "unit": "ml", "qty": 20})
            with self.assertRaises(Invalid):
                add_lot(db, {"name": "Перец", "unit": "pcs", "qty": True})


if __name__ == "__main__":
    unittest.main()
