from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT.parents[1] / "shared"))

from datetime import date
from decimal import Decimal, InvalidOperation
import sqlite3

from analyze import make_orders
from portfolio_web.csv_input import records
from portfolio_web.server import launch

CONFIG = {
    "title": "Аналитика продаж на маркетплейсах", "slug": "marketplace-analytics", "port": 8714,
    "description": "Загрузите заказы из разных каналов и сравните выручку, возвраты и повторные покупки по месячным когортам.",
    "fields": [{"id": "orders", "label": "Выгрузка заказов", "type": "file", "accept": ".csv,text/csv",
                "hint": "Столбцы order_date, channel, gross, returned, customer_id. Дата ГГГГ-ММ-ДД, возврат 0 или 1."}],
}


def analyze(data):
    orders = []
    columns = ("order_date", "channel", "gross", "returned", "customer_id")
    for line, row in records(data["orders"], columns):
        try:
            date_value = date.fromisoformat(row["order_date"])
            gross = Decimal(row["gross"])
            if (date_value.isoformat() != row["order_date"] or not gross.is_finite()
                    or not 0 <= gross <= 1_000_000_000 or gross * 100 != (gross * 100).to_integral_value()
                    or row["returned"] not in {"0", "1"} or not row["channel"] or not row["customer_id"]):
                raise ValueError
        except (ValueError, InvalidOperation) as error:
            raise ValueError(f"Строка {line}. Проверьте дату, сумму в рублях, статус возврата, канал и покупателя.") from error
        orders.append((date_value.isoformat(), row["channel"], int(gross * 100),
                       int(row["returned"]), row["customer_id"]))
    if not orders:
        raise ValueError("Выгрузка должна содержать хотя бы один заказ.")
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE orders (order_date TEXT, channel TEXT, gross INTEGER, returned INTEGER, customer_id TEXT)")
        connection.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", orders)
        channel_metrics = connection.execute((PROJECT / "metrics.sql").read_text(encoding="utf-8")).fetchall()
        cohorts = connection.execute((PROJECT / "cohorts.sql").read_text(encoding="utf-8")).fetchall()
    return {
        "metrics": [["Заказы", len(orders)], ["Выручка за вычетом возвратов, ₽", sum(row[3] for row in channel_metrics) / 100],
                    ["Возвраты, %", round(sum(item[3] for item in orders) * 100 / len(orders), 2)],
                    ["Каналы", len({item[1] for item in orders})]],
        "sections": [
            {"title": "Динамика по каналам", "columns": ["Месяц", "Канал", "Заказы", "Выручка, ₽", "Возвраты, %", "Изменение выручки, %"],
             "note": "Изменение считается относительно предыдущего доступного месяца того же канала.",
             "rows": [[month, channel, count, revenue / 100, returns, growth]
                      for month, channel, count, revenue, returns, growth in channel_metrics]},
            {"title": "Удержание покупателей", "columns": ["Месяц первой покупки", "Месяц активности", "Размер когорты", "Активные", "Удержание, %"],
             "note": "Покупатели объединяются по customer_id во всех каналах. Учитываются заказы из загруженного периода, включая возвраты.",
             "rows": cohorts},
        ],
    }


def demo():
    return {"orders": make_orders().to_csv(index=False)}


if __name__ == "__main__":
    launch(PROJECT, CONFIG, analyze, demo)
