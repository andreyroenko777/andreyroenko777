import json
from pathlib import Path
import unittest

from compare import compare

ROOT = Path(__file__).parents[1] / "examples"


def spec(schema, request=True):
    content = {"application/json": {"schema":schema}}
    operation = {"responses":{"200":{"description":"Готово"}}}
    if request:
        operation["requestBody"] = {"content":content}
    else:
        operation["responses"]["200"]["content"] = content
    return {"openapi":"3.1.0", "paths":{"/sample":{"post":operation}}}


class ComparisonTest(unittest.TestCase):
    def test_examples_are_actionable(self):
        old, new, registry = [(ROOT / name).read_text(encoding="utf-8")
                              for name in ("before.yaml", "after.json", "consumers.csv")]
        report = compare(old, new, registry)
        self.assertEqual(report["counts"], {"compatible":2,"breaking":5})
        self.assertEqual(report["unmatched"][0]["path"], "/archive")
        removed = next(item for item in report["changes"] if item["path"] == "/slots/legacy")
        self.assertEqual(removed["consumers"], ["Виджет расписания"])
        self.assertTrue(all(item["acceptance"] for item in report["changes"]))

    def test_request_and_response_use_opposite_rules(self):
        before = {"type":"string","enum":["a"]}
        after = {"type":"string","enum":["a","b"]}
        for request, expectation in ((True, "compatible"), (False, "breaking")):
            with self.subTest(request=request):
                report = compare(json.dumps(spec(before, request)), json.dumps(spec(after, request)), "")
                self.assertEqual(report["counts"], {expectation:1})
                self.assertIn('"b"', report["changes"][0]["message"])

    def test_recursive_and_missing_reference_become_review_items(self):
        for pointer in ("#/components/schemas/Loop","#/components/schemas/Missing"):
            with self.subTest(pointer=pointer):
                before = spec({"type":"object","properties":{"name":{"type":"string"}}})
                after = spec({"$ref":pointer})
                after["components"] = {"schemas":{"Loop":{"$ref":"#/components/schemas/Loop"}}}
                report = compare(json.dumps(before), json.dumps(after), "")
                self.assertEqual(report["counts"], {"review":1})

    def test_unchanged_supported_specification_has_no_changes(self):
        source = json.dumps(spec({"type":"number"}))
        self.assertEqual(compare(source, source, "")["changes"], [])

    def test_invalid_inputs_are_reported(self):
        with self.assertRaisesRegex(ValueError, "Повторяющийся ключ"):
            compare('{"openapi":"3.1.0","paths":{},"paths":{}}', json.dumps(spec({})), "")
        with self.assertRaisesRegex(ValueError, "справочнике потребителей"):
            source = json.dumps(spec({}))
            compare(source, source, "who,path\nавтор,/sample")


if __name__ == "__main__":
    unittest.main()
