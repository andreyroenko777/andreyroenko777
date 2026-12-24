"""Приёмочные проверки планировщика выездов."""
import csv
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from werkzeug.datastructures import MultiDict

from app import create_app
from planner import (HEADERS, Invalid, build_plan, parse_crews, parse_jobs, parse_travel,
                     rows_for, visit_changes)

DEMO = Path(__file__).parent / "demo"


def demo():
    return {key: (DEMO / f"{key}.csv").read_text(encoding="utf-8") for key in HEADERS}


def parse(sources):
    crews = parse_crews(rows_for(sources["crews"], "crews"))
    jobs = parse_jobs(rows_for(sources["jobs"], "jobs"), crews)
    return crews, jobs, parse_travel(rows_for(sources["travel"], "travel"))


class RoutingTests(unittest.TestCase):
    def test_wait_skills_and_fixed_visit(self):
        plan = build_plan(*parse(demo()))
        north, south = plan["routes"]
        self.assertEqual([(v["job"], v["start"], v["fixed"]) for v in north["visits"]],
                         [("З-102", 510, False), ("З-101", 600, True), ("З-104", 690, False)])
        self.assertEqual(north["visits"][0]["wait"], 10)
        self.assertEqual(south["visits"][0]["job"], "З-103")
        self.assertEqual(south["return_at"], 792)
        self.assertIn("навыков", plan["unassigned"][0]["reasons"][0])

    def test_conflicting_fixed_visits_point_to_second_row(self):
        sources = demo()
        sources["jobs"] += "З-106,ПАРК,09:00,11:00,30,1,монтаж,СЕВЕР,10:00\n"
        with self.assertRaisesRegex(Invalid, "З-106") as failed:
            build_plan(*parse(sources))
        self.assertEqual(failed.exception.job, 5)

    def test_direction_and_return_constraints(self):
        sources = {
            "crews": "crew,start,end,start_point,end_point,skills\nB1,08:00,09:00,BASE,BASE,ремонт\n",
            "jobs": "job,point,opens,closes,duration,priority,skills,fixed_crew,fixed_start\nJ,SHOP,08:00,09:00,20,1,ремонт,,\n",
            "travel": "origin,destination,minutes\nBASE,SHOP,15\n",
        }
        plan = build_plan(*parse(sources))
        self.assertIn("направлений", plan["unassigned"][0]["reasons"][0])
        sources["travel"] += "SHOP,BASE,30\n"
        plan = build_plan(*parse(sources))
        self.assertIn("смены", plan["unassigned"][0]["reasons"][0])
        sources["crews"] = sources["crews"].replace("09:00", "09:05")
        self.assertEqual(build_plan(*parse(sources))["routes"][0]["return_at"], 545)

    def test_versions_preserve_fixed_and_are_deterministic(self):
        sources = demo()
        first = build_plan(*parse(sources))
        self.assertEqual(first, build_plan(*parse(sources)))
        sources["jobs"] += "З-106,ПАРК,10:45,11:30,20,1,монтаж,,\n"
        second = build_plan(*parse(sources))
        delta = visit_changes(first, second)
        self.assertIn("З-106", [row["job"] for row in delta])
        self.assertNotIn("З-101", [row["job"] for row in delta])

    def test_invalid_csv_and_shift_use_readable_errors(self):
        sources = demo()
        sources["travel"] += "ЦЕНТР,ПОРТ,15\n"
        with self.assertRaisesRegex(Invalid, "повтор"):
            parse(sources)
        with self.assertRaisesRegex(Invalid, "заголовок"):
            rows_for("name,test\n", "jobs")
        with self.assertRaisesRegex(Invalid, "начаться"):
            parse_crews(rows_for(sources["crews"].replace("08:00,15:00", "20:00,08:00"), "crews"))

    def test_restart_exports_and_no_version_on_error(self):
        with TemporaryDirectory() as directory:
            directory = Path(directory)
            client = create_app(directory).test_client()
            sources = demo()
            fields = {"title": "Свой тест", "day": "2026-12-24"}
            self.assertEqual(client.post("/prepare", data={**sources, **fields}).status_code, 200)
            form = MultiDict([*fields.items(), ("crews", sources["crews"]), ("travel", sources["travel"])])
            form.setlistdefault("base", [])
            for row in rows_for(sources["jobs"], "jobs"):
                for key, value in row.items():
                    form.add(key, value)
            broken = form.copy()
            broken.setlist("fixed_start", ["11:00", "", "", "", ""])
            self.assertEqual(client.post("/calculate", data=broken).status_code, 422)
            saved = client.post("/calculate", data=form)
            self.assertEqual(saved.location, "/plans/1")
            client = create_app(directory).test_client()
            self.assertIn("Свой тест", client.get("/").text)
            self.assertIn("З-101", client.get(saved.location).text)
            report = client.get(saved.location + "/export/routes.csv").data.decode("utf-8-sig")
            rows = {row["Заявка"]: row for row in csv.DictReader(StringIO(report), delimiter=";")}
            self.assertEqual(rows["З-101"]["Начало"], "10:00")
            self.assertEqual(client.get(saved.location + "/edit?sources=1").status_code, 200)


if __name__ == "__main__":
    unittest.main()
