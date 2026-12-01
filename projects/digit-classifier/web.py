from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT.parents[1] / "shared"))

import csv
import gzip
from collections import Counter
from functools import lru_cache
from heapq import nsmallest
from io import StringIO
from random import Random

from portfolio_web.server import launch

CONFIG = {
    "title": "Распознавание рукописных цифр", "slug": "digit-classifier", "port": 8716,
    "description": "Нарисуйте цифру, откройте пример или загрузите матрицу яркости и посмотрите, какие метки получили ближайшие изображения.",
    "action": "Распознать цифру",
    "fields": [{"id": "pixels", "label": "Изображение цифры 8×8", "type": "pixels", "accept": ".csv,text/csv",
                "hint": "Нарисуйте цифру на сетке или вставьте 8 строк по 8 целых значений от 0 до 16."}],
}


@lru_cache(maxsize=1)
def examples():
    with gzip.open(PROJECT / "digits.csv.gz", "rt", encoding="ascii", newline="") as source:
        values = [tuple(map(int, row)) for row in csv.reader(source)]
    Random(42).shuffle(values)
    return values[:-300], values[-300:]


def classify(pixels):
    training, _ = examples()
    neighbors = nsmallest(7, training, key=lambda row: sum((a - b) ** 2 for a, b in zip(row, pixels)))
    votes = Counter(row[-1] for row in neighbors)
    return votes.most_common()


def analyze(data):
    message = "Укажите матрицу 8×8 с целыми значениями от 0 до 16."
    try:
        values = [list(map(int, row)) for row in csv.reader(StringIO(data["pixels"]), strict=True)]
    except (ValueError, csv.Error) as error:
        raise ValueError(message) from error
    if len(values) != 8 or any(len(row) != 8 for row in values):
        raise ValueError(message)
    pixels = [value for row in values for value in row]
    if not all(0 <= value <= 16 for value in pixels):
        raise ValueError(message)
    if not any(pixels):
        raise ValueError("Нарисуйте цифру или загрузите непустую матрицу.")
    votes = classify(pixels)
    best, count = votes[0]
    return {
        "metrics": [["Предсказанная цифра", best], ["Голоса за цифру", f"{count} из 7"]],
        "sections": [
            {"title": "Ближайшие изображения", "columns": ["Цифра", "Количество голосов"],
             "note": "Семь ближайших примеров голосуют за цифру. Доля голосов показывает согласие соседей.",
             "rows": [list(row) for row in votes]},
            {"title": "Входная матрица", "columns": [str(i) for i in range(1, 9)], "rows": values},
        ],
    }


def demo():
    _, test = examples()
    pixels = test[1][:-1]
    return {"pixels": "\n".join(",".join(map(str, pixels[start:start + 8])) for start in range(0, 64, 8))}


if __name__ == "__main__":
    launch(PROJECT, CONFIG, analyze, demo)
