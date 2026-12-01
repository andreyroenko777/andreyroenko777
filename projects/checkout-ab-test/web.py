from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT.parents[1] / "shared"))

from collections import Counter
import math
import sqlite3

from analyze import simulate
from portfolio_web.csv_input import records
from portfolio_web.server import launch

CONFIG = {
    "title": "Анализ A/B-теста оформления заказа", "slug": "checkout-ab-test", "port": 8713,
    "description": "Загрузите участников и журнал событий, чтобы проверить воронку, эффект на оплату и качество данных эксперимента.",
    "fields": [
        {"id": "assignments", "label": "Назначения вариантов", "type": "file", "accept": ".csv,text/csv",
         "hint": "Столбцы user_id, variant. Группы A и B."},
        {"id": "events", "label": "Журнал событий", "type": "file", "accept": ".csv,text/csv",
         "hint": "Столбцы user_id, event, event_time. Время в целых секундах."},
    ],
}
STEPS = {"checkout_opened", "details_submitted", "paid"}


def wilson(success, total):
    z = 1.959964
    proportion = success / total
    scale = 1 + z * z / total
    center = (proportion + z * z / (2 * total)) / scale
    radius = z * math.sqrt((proportion * (1 - proportion) + z * z / (4 * total)) / total) / scale
    return center - radius, center + radius


def analyze(data):
    assigned = {}
    for line, row in records(data["assignments"], ("user_id", "variant")):
        user, group = row["user_id"], row["variant"]
        if not user or group not in {"A", "B"} or user in assigned:
            raise ValueError(f"Назначения, строка {line}. Нужны уникальный user_id и вариант A или B.")
        assigned[user] = group
    if set(assigned.values()) != {"A", "B"}:
        raise ValueError("Добавьте участников в обе группы.")
    events = set()
    duplicates = ignored = unknown_users = 0
    for line, row in records(data["events"], ("user_id", "event", "event_time")):
        user, event = row["user_id"], row["event"]
        if not user:
            raise ValueError(f"События, строка {line}. Заполните user_id.")
        if event not in STEPS:
            ignored += 1
            continue
        if user not in assigned:
            unknown_users += 1
            continue
        try:
            timestamp = int(row["event_time"])
            if not 0 <= timestamp < 2**63:
                raise ValueError
        except ValueError as error:
            raise ValueError(f"События, строка {line}. Время должно быть целым неотрицательным числом секунд.") from error
        item = (user, event, timestamp)
        if item in events:
            duplicates += 1
        events.add(item)
    with sqlite3.connect(":memory:") as connection:
        connection.executescript("""
            CREATE TABLE assignments (user_id TEXT PRIMARY KEY, variant TEXT);
            CREATE TABLE events (user_id TEXT, event TEXT, event_time INTEGER);
            CREATE INDEX events_lookup ON events(user_id, event, event_time);
        """)
        connection.executemany("INSERT INTO assignments VALUES (?, ?)", assigned.items())
        connection.executemany("INSERT INTO events VALUES (?, ?, ?)", events)
        sql = (PROJECT / "funnel.sql").read_text(encoding="utf-8")
        rows = connection.execute(
            f"SELECT variant, count(*), sum(opened), sum(submitted), sum(paid) FROM ({sql.rstrip().rstrip(';')}) GROUP BY variant ORDER BY variant"
        ).fetchall()
    (_, size_a, _, _, paid_a), (_, size_b, _, _, paid_b) = rows
    a, b = paid_a / size_a, paid_b / size_b
    a_low, a_high = wilson(paid_a, size_a)
    b_low, b_high = wilson(paid_b, size_b)
    effect = b - a
    lower = effect - math.hypot(b - b_low, a_high - a)
    upper = effect + math.hypot(b_high - b, a - a_low)
    interpretation = "Интервал включает ноль." if lower <= 0 <= upper else "Интервал не включает ноль."
    group_counts = Counter(assigned.values())
    return {
        "metrics": [["Участники", len(assigned)], ["Разница B − A, п. п.", round(effect * 100, 2)],
                    ["95%-й интервал, п. п.", f"{lower * 100:.2f} … {upper * 100:.2f}"]],
        "sections": [
            {"title": "Воронка и эффект", "note": interpretation + " Интервал Ньюкомба для независимых долей. Проверьте дизайн и распределение эксперимента перед принятием решения.",
             "columns": ["Вариант", "Участники", "Открыли форму", "Заполнили данные", "Оплатили", "Конверсия, %"],
             "rows": [list(row) + [round(row[4] * 100 / row[1], 2)] for row in rows]},
            {"title": "Диагностика данных", "columns": ["Показатель", "Количество"], "rows": [
                ["Назначения в варианте A", group_counts["A"]], ["Назначения в варианте B", group_counts["B"]],
                ["Повторные записи событий", duplicates], ["События остальных типов", ignored],
                ["События без назначения", unknown_users],
             ]},
        ],
    }


def demo():
    assignments, events = simulate(users=800)
    return {"assignments": assignments.to_csv(index=False), "events": events.to_csv(index=False)}


if __name__ == "__main__":
    launch(PROJECT, CONFIG, analyze, demo)
