from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT.parents[1] / "shared"))

from document_drift import compare, display
from portfolio_web.server import launch

CONFIG = {
    "title": "Сравнение версий документов", "slug": "document-drift", "port": 8712,
    "description": "Загрузите две версии Markdown и просмотрите добавления, переносы, переименования и изменения разделов.",
    "fields": [
        {"id": "before", "label": "Исходная версия", "type": "file", "accept": ".md,.txt,text/plain",
         "required": False},
        {"id": "after", "label": "Новая версия", "type": "file", "accept": ".md,.txt,text/plain",
         "required": False},
    ],
}
LABELS = {"moved": "Перенос", "renamed": "Переименование", "modified": "Правка",
          "removed": "Удаление", "added": "Добавление"}


def analyze(data):
    before, after = data["before"], data["after"]
    if not (before.strip() or after.strip()):
        raise ValueError("Добавьте хотя бы одну версию документа.")
    if max(len(before.splitlines()), len(after.splitlines())) > 3000:
        raise ValueError("Для сравнения в браузере используйте документы до 3000 строк.")
    report = compare(before, after)
    changes = []
    for change in report["changes"]:
        operations = ", ".join(LABELS[kind] for kind in change["kinds"])
        title = f"{operations} · {display(change.get('before'))} → {display(change.get('after'))}"
        changes.append({
            "title": title,
            "edits": [[[f"{line['line']}  {line['text']}" for line in edit[side]]
                       for side in ("before", "after")] for edit in change.get("edits", [])],
        })
    uncertain = [[", ".join(map(display, group[side])) for side in ("before", "after")]
                 for group in report["ambiguous"]]
    return {
        "metrics": [[label, sum(kind in change["kinds"] for change in report["changes"])]
                    for kind, label in LABELS.items()] + [["Неоднозначные совпадения", len(uncertain)]],
        "sections": [
            {"title": "Изменения по разделам", "diffs": changes,
             "note": "Раскройте нужный раздел для просмотра строк." if changes else "Изменённых разделов нет."},
            {"title": "Требуют проверки", "columns": ["В исходной версии", "В новой версии"],
             "note": "Повторяющиеся заголовки сопоставьте вручную." if uncertain else "Неоднозначных совпадений нет.",
             "rows": uncertain},
        ],
    }


def demo():
    return {
        "before": "# Согласование заказа\n\n## Срок\nОтвет в течение 5 дней.\n\n## Поддержка\nsupport@example.com",
        "after": "# Согласование заказа\n\n## Поддержка\nsupport@example.com\n\n## Срок\nОтвет в течение 3 дней.",
    }


if __name__ == "__main__":
    launch(PROJECT, CONFIG, analyze, demo)
