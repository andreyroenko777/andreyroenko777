from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT.parents[1] / "shared"))

import csv
from io import StringIO

from csv_quality import inspect_rows
from portfolio_web.server import launch

CONFIG = {
    "title": "Проверка качества CSV", "slug": "csv-quality-check", "port": 8711,
    "description": "Проверьте выгрузку перед импортом. Отчёт покажет пропуски, дубли ключей и строки с нарушенной структурой.",
    "fields": [
        {"id": "data", "label": "Выгрузка CSV", "type": "file", "accept": ".csv,text/csv",
         "hint": "Выберите файл UTF-8 или вставьте содержимое."},
        {"id": "delimiter", "label": "Разделитель", "type": "select", "required": False, "options": [
            [",", "Запятая"], [";", "Точка с запятой"], ["\t", "Табуляция"], ["|", "Вертикальная черта"],
        ]},
        {"id": "keys", "label": "Столбцы ключа", "required": False,
         "hint": "Укажите имена через запятую для проверки простого или составного ключа."},
    ],
}


def analyze(data):
    keys = [key.strip() for key in data["keys"].split(",") if key.strip()]
    if len(set(keys)) != len(keys):
        raise ValueError("Имя столбца ключа должно встречаться один раз.")
    if data["delimiter"] not in {",", ";", "\t", "|"}:
        raise ValueError("Выберите разделитель из списка.")
    try:
        report = inspect_rows(StringIO(data["data"].lstrip("\ufeff"), newline=""), data["delimiter"], keys)
    except csv.Error as error:
        raise ValueError(f"Не удалось разобрать структуру CSV. {error}") from error
    complete_rows = report["rows"] - report["malformed_rows"]
    return {
        "metrics": [
            ["Проверка", "Пройдена" if report["passed"] else "Есть замечания"],
            ["Строки данных", report["rows"]],
            ["Строки с неверным числом полей", report["malformed_rows"]],
            ["Строки с пустым ключом", report["missing_key_rows"] if keys else None],
            ["Повторные строки по ключу", report["duplicate_key_rows"] if keys else None],
        ],
        "sections": [{"title": "Заполненность столбцов", "columns": ["Столбец", "Пропуски", "Заполнено, %"],
                      "note": "Строки с неверным числом полей не входят в расчёт заполненности.",
                      "rows": [[name, missing, round((complete_rows - missing) * 100 / complete_rows, 2) if complete_rows else None]
                               for name, missing in report["missing_values"].items()]}],
    }


def demo():
    return {"data": (PROJECT / "example.csv").read_text(encoding="utf-8-sig"), "delimiter": ",",
            "keys": "order_id"}


if __name__ == "__main__":
    launch(PROJECT, CONFIG, analyze, demo)
