import tempfile
import unittest
from pathlib import Path

from app import Conflict, InputError, calculate, demo, prepare, save, validate


class PurchaseCompareTest(unittest.TestCase):
    def test_first_change_and_horizons(self):
        comparison = validate(demo())
        result = calculate(comparison)
        self.assertEqual(result["leaders"], [1])
        self.assertEqual(result["switch"], {"month": 9, "before": [0], "after": [1]})
        self.assertEqual(result["options"][0]["total"], "19400.00")
        comparison["months"] = 3
        result = calculate(comparison)
        self.assertEqual(result["leaders"], [0])
        self.assertEqual(result["options"][1]["payments"], 0)

    def test_tie_and_exact_money(self):
        data = demo()
        data["months"] = 3
        for option in data["options"]:
            option.update(price="0,10", delivery="0", recurring="0.10", every=2)
        result = calculate(validate(data))
        self.assertEqual(result["leaders"], [0, 1])
        self.assertEqual(result["options"][0]["total"], "0.20")
        self.assertIsNone(result["switch"])

    def test_no_periodic_costs(self):
        data = demo()
        data["options"][0].update(price="400", delivery="0", recurring="0")
        result = calculate(validate(data))
        self.assertEqual(result["leaders"], [0])
        self.assertEqual(result["options"][0]["total"], "400.00")
        self.assertEqual(result["options"][0]["payments"], 0)

    def test_invalid_amount_and_source(self):
        for field, value in [("price", "-10"), ("price", "NaN"), ("price", "0.001"),
                             ("every", 0), ("url", "javascript:alert(1)")]:
            data = demo()
            data["options"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(InputError):
                validate(data)

    def test_stale_editor_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "compare.sqlite"
            prepare(database)
            data = validate(demo())
            record, revision = save(database, data)
            self.assertEqual(save(database, data, record, revision), (record, 2))
            with self.assertRaises(Conflict):
                save(database, data, record, revision)


if __name__ == "__main__":
    unittest.main()
