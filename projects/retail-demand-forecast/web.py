from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT.parents[1] / "shared"))

from collections import defaultdict
from datetime import date, timedelta
from statistics import median

from portfolio_web.csv_input import records
from portfolio_web.server import launch

CONFIG = {
    "title": "Планирование спроса на завтра", "slug": "retail-demand-forecast", "port": 8715,
    "description": "Получите прогноз продаж по товарам, проверьте его на последних семи днях и укажите запланированные акции.",
    "fields": [
        {"id": "sales", "label": "Ежедневные продажи", "type": "file", "accept": ".csv,text/csv",
         "hint": "date, sku, units, promo. Даты ГГГГ-ММ-ДД, промо 0 или 1. Не меньше 35 дней подряд на товар."},
        {"id": "promos", "label": "Товары на акции завтра", "required": False,
         "hint": "Укажите артикулы через запятую. Для остальных товаров считается обычный день."},
    ],
}


def forecast(history, day, promotion):
    window = history[-56:]
    same_day = [units for current, units, promo in window if current.weekday() == day.weekday() and promo == promotion]
    batch = [units for _, units, promo in window if promo == promotion]
    if len(same_day) >= 3:
        return median(same_day), "День недели и промо"
    if len(batch) >= 5:
        return median(batch), "Медиана дней с таким же статусом промо"
    return history[-7][1], "Продажи неделю назад · мало наблюдений для промо"


def analyze(data):
    sales = defaultdict(dict)
    for line, row in records(data["sales"], ("date", "sku", "units", "promo")):
        try:
            day = date.fromisoformat(row["date"])
            units = int(row["units"])
            sku = row["sku"]
            if (day.isoformat() != row["date"] or day == date.max or not 0 <= units <= 1_000_000_000
                    or not sku or len(sku) > 80 or "," in sku or row["promo"] not in {"0", "1"}
                    or day in sales[sku]):
                raise ValueError
        except ValueError as error:
            raise ValueError(f"Строка {line}. Нужна уникальная дата на артикул, целое количество и промо 0 или 1.") from error
        sales[sku][day] = (units, row["promo"] == "1")
    if not sales:
        raise ValueError("Добавьте историю продаж.")
    promo_skus = {sku.strip() for sku in data["promos"].split(",") if sku.strip()}
    if unknown := promo_skus - sales.keys():
        raise ValueError(f"Нет истории по товарам на акции · {', '.join(sorted(unknown))}.")
    end = max(max(series) for series in sales.values())
    next_day = end + timedelta(days=1)
    predictions, scores = [], []
    actual_total = baseline_total = model_total = 0
    for sku, series in sorted(sales.items()):
        dates = sorted(series)
        if len(dates) < 35 or len(dates) != (dates[-1] - dates[0]).days + 1 or dates[-1] != end:
            raise ValueError(f"Артикул «{sku}» должен иметь хотя бы 35 дней подряд до {end}. Добавьте нулевые продажи отдельными строками.")
        history = [(day, *series[day]) for day in dates]
        model_error = baseline_error = 0
        for index in range(len(history) - 7, len(history)):
            day, actual, promo = history[index]
            expected, _ = forecast(history[:index], day, promo)
            model_error += abs(actual - expected)
            baseline_error += abs(actual - history[index - 7][1])
            actual_total += actual
        model_total += model_error
        baseline_total += baseline_error
        scores.append([sku, round(model_error / 7, 2), round(baseline_error / 7, 2)])
        use_baseline = baseline_error < model_error
        promotion = sku in promo_skus
        expected, method = forecast(history, next_day, promotion)
        if use_baseline and not promotion:
            expected, method = history[-7][1], "Продажи неделю назад · ниже ошибка при проверке"
        predictions.append([sku, "Да" if promotion else "Нет", round(expected, 1), method])
    wape = lambda error: round(100 * error / actual_total, 2) if actual_total else None
    return {
        "metrics": [["Дата прогноза", next_day.isoformat()], ["Товаров", len(predictions)],
                    ["WAPE сезонной модели, %", wape(model_total)], ["WAPE неделю назад, %", wape(baseline_total)]],
        "sections": [
            {"title": "Прогноз на следующий день", "columns": ["Артикул", "Акция", "Продажи, шт.", "Основание"],
             "note": "Прогноз оценивает продажи. Для заказа у поставщика отдельно учитывайте остатки и сроки поставки.",
             "rows": predictions},
            {"title": "Проверка на последних семи днях", "columns": ["Артикул", "Средняя ошибка модели, шт.", "Средняя ошибка базового правила, шт."],
             "note": "Каждый день проверяется только на продажах, известных до него. WAPE равен сумме абсолютных ошибок, делённой на сумму реальных продаж.",
             "rows": scores},
        ],
    }


def demo():
    from random import Random

    rng = Random(42)
    rows = ["date,sku,units,promo"]
    for sku, base in (("tea", 18), ("coffee", 32), ("cocoa", 10)):
        for offset in range(63):
            day = date(2026, 8, 1) + timedelta(days=offset)
            promo = rng.random() < 0.3
            units = base + (7 if day.weekday() >= 5 else 0) + (9 if promo else 0) + rng.randint(-3, 3)
            rows.append(f"{day},{sku},{units},{int(promo)}")
    return {"sales": "\n".join(rows), "promos": "coffee"}


if __name__ == "__main__":
    launch(PROJECT, CONFIG, analyze, demo)
