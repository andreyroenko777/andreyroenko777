from pathlib import Path
import json
import tempfile
import unittest

from app import create_app
from compare import compare
from schema import model_type

ROOT = Path(__file__).resolve().parents[1]
MODEL = (ROOT / "examples/model.json").read_text(encoding="utf-8")
SQL = (ROOT / "examples/schema.sql").read_text(encoding="utf-8")
MATCHING = SQL.replace("note varchar(80) NOT NULL", "note character varying(80)").replace(
    "FOREIGN KEY (session_no, course_id)", "UNIQUE (member_id, course_id), FOREIGN KEY (course_id, session_no)")


class ComparisonTest(unittest.TestCase):
    def test_example_differences(self):
        report = compare(MODEL, SQL)
        self.assertEqual(report["counts"], {"difference": 3, "extra": 1, "review": 0})
        self.assertEqual([link["found"] for link in report["links"]], [False, True])

    def test_aliases_and_postgres_implicit_non_null_match(self):
        report = compare(MODEL, MATCHING)
        self.assertEqual(report["verdict"], "Модель совпадает")
        self.assertEqual(model_type("INT[][]"), model_type("integer[3]"))
        self.assertEqual(model_type("timestamptz(3)"), model_type("timestamp(3) with time zone"))

    def test_alter_lookup_and_quoted_identifiers(self):
        model = {"tables": [{"name": "public.\"Rooms.2026\"",
                            "columns": {"\"RoomID\"": {"type": "int", "nullable": False}},
                            "primary_key": ["\"RoomID\""]}]}
        sql = '''CREATE TABLE public."Rooms.2026" ("RoomID" integer);
                 ALTER TABLE ONLY public."Rooms.2026" ADD PRIMARY KEY ("RoomID");'''
        self.assertEqual(compare(json.dumps(model), sql)["findings"], [])

    def test_default_reference_to_primary_and_ambiguous_types(self):
        report = compare(MODEL, MATCHING.replace("public.members (id),", "public.members,"))
        self.assertEqual(report["findings"], [])
        report = compare(MODEL, MATCHING.replace("name text", "name catalog.some_domain"))
        self.assertEqual(report["counts"]["review"], 1)
        self.assertNotEqual(report["verdict"], "Модель совпадает")

    def test_unsupported_sql_makes_report_inconclusive(self):
        report = compare(MODEL, MATCHING + "DROP TABLE public.sessions;")
        self.assertEqual(report["verdict"], "Нужна ручная проверка")
        self.assertEqual(report["counts"]["review"], 1)

    def test_primary_order_is_compared(self):
        report = compare(MODEL, MATCHING.replace("PRIMARY KEY (course_id, number)", "PRIMARY KEY (number, course_id)"))
        self.assertTrue(any(f["rule"] == "Первичный ключ" and f["location"] == "public.sessions"
                            for f in report["findings"]))

    def test_incomplete_or_invalid_sources(self):
        with self.assertRaisesRegex(ValueError, "синтаксическую"):
            compare(MODEL, "CREATE TABLE")
        with self.assertRaisesRegex(ValueError, "повторяется"):
            compare('{"tables": [], "tables": []}', SQL)
        with self.assertRaisesRegex(ValueError, "уникальный ключ"):
            compare(MODEL.replace('"references": [', '"references": ["not_a_column",'), SQL)

    def test_reports_survive_restart_and_export(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            form = {"title": "Сверка курса", "model": MODEL, "sql": SQL}
            result = create_app(path).test_client().post("/reports", data=form)
            self.assertEqual(result.status_code, 303)
            reopened = create_app(path).test_client()
            self.assertIn("Сверка курса", reopened.get("/reports/1").get_data(as_text=True))
            filtered = reopened.get("/reports/1?level=review").get_data(as_text=True)
            self.assertIn("По этому фильтру строк нет.", filtered)
            self.assertIn("Обязательность", reopened.get("/reports/1/export").get_data(as_text=True))
            self.assertEqual(403, reopened.post("/reports", data=form,
                                                 headers={"Origin": "http://example.test"}).status_code)


if __name__ == "__main__":
    unittest.main()
