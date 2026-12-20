"""Чтение складских выгрузок и расчёт готовности заказов."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import csv
from io import StringIO
import re

HEADERS = {
    "bom": ("bundle", "component", "qty"),
    "stock": ("sku", "on_hand", "committed"),
    "orders": ("order_id", "bundle", "qty", "priority", "created_at"),
}
LABELS = {"bom": "Состав наборов", "stock": "Остатки", "orders": "Очередь заказов"}
MAX_ROWS = 1500
MAX_INPUT = 512_000
MAX_EXPANDED_QUANTITY = 10**12
MAX_PARTS_PER_KIT = 300
MAX_CHECKS = 30_000
SKU = re.compile(r"[\w][\w.-]{0,59}")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")


def read_csv(source, kind):
    label = LABELS[kind]
    source = source.removeprefix("\ufeff")
    if len(source.encode("utf-8")) > MAX_INPUT:
        raise ValueError(f"{label}. Максимальный размер файла — 500 КиБ.")
    first_line = source.partition("\n")[0]
    delimiter = ";" if ";" in first_line and "," not in first_line else ","
    reader = csv.reader(StringIO(source, newline=""), delimiter=delimiter, strict=True)
    try:
        if tuple(value.strip() for value in next(reader, [])) != HEADERS[kind]:
            columns = ", ".join(HEADERS[kind])
            raise ValueError(f"{label}. Ожидаемые столбцы в указанном порядке — {columns}.")
        count = 0
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not row:
                continue
            count += 1
            if count > MAX_ROWS:
                raise ValueError(f"{label}. Допустимо до {MAX_ROWS} строк с данными.")
            context = f"{label}, строка {line}"
            if len(row) != len(HEADERS[kind]):
                raise ValueError(f"{context}. Проверьте число столбцов.")
            yield context, tuple(value.strip() for value in row)
        if count == 0 and kind != "stock":
            raise ValueError(f"{label}. Добавьте хотя бы одну строку.")
    except csv.Error as error:
        raise ValueError(f"{label}, строка {reader.line_num}. Проверьте кавычки и формат CSV.") from error


def identifier(value, context, column):
    if not SKU.fullmatch(value):
        raise ValueError(f"{context}. Поле {column} должно содержать от 1 до 60 букв, цифр или знаков _-. и начинаться с буквы, цифры или _.")
    return value


def quantity(value, context, column, minimum=0):
    if not re.fullmatch(r"[0-9]{1,7}", value) or not minimum <= int(value) <= 1_000_000:
        raise ValueError(f"{context}. Поле {column} должно быть целым числом от {minimum} до 1000000.")
    return int(value)


def registered_at(value, context):
    try:
        if not TIMESTAMP.fullmatch(value):
            raise ValueError
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError) as error:
        raise ValueError(f"{context}. Укажите дату и время created_at с часовым поясом, например 2026-12-20T08:30:00+03:00.") from error


def bill_of_materials(source):
    compositions = defaultdict(dict)
    for context, (bundle, part, amount) in read_csv(source, "bom"):
        bundle = identifier(bundle, context, "bundle")
        part = identifier(part, context, "component")
        if part in compositions[bundle]:
            raise ValueError(f"{context}. Пара «{bundle} / {part}» уже определена.")
        compositions[bundle][part] = quantity(amount, context, "qty", 1)
    return compositions


def cycle_path(unresolved):
    path = []
    position = {}
    bundle = next(iter(unresolved))
    while bundle not in position:
        position[bundle] = len(path)
        path.append(bundle)
        bundle = min(unresolved[bundle])
    return " → ".join(path[position[bundle]:] + [bundle])


def expand(compositions):
    # Поднабор раскрывается один раз. После него разблокируются родительские наборы.
    unresolved = {
        bundle: set(parts).intersection(compositions)
        for bundle, parts in compositions.items()
    }
    parents = defaultdict(list)
    for bundle, dependencies in unresolved.items():
        for part in dependencies:
            parents[part].append(bundle)
    ready = [bundle for bundle, dependencies in unresolved.items() if not dependencies]
    expanded = {}
    while ready:
        bundle = ready.pop()
        totals = Counter()
        for part, amount in compositions[bundle].items():
            if part in expanded:
                for leaf, leaf_amount in expanded[part].items():
                    totals[leaf] += amount * leaf_amount
            else:
                totals[part] += amount
        if len(totals) > MAX_PARTS_PER_KIT or max(totals.values()) > MAX_EXPANDED_QUANTITY:
            raise ValueError(f"Состав набора «{bundle}» превышает лимит в {MAX_PARTS_PER_KIT} деталей разных видов или {MAX_EXPANDED_QUANTITY} единиц одной детали.")
        expanded[bundle] = totals
        del unresolved[bundle]
        for parent in parents[bundle]:
            unresolved[parent].remove(bundle)
            if not unresolved[parent]:
                ready.append(parent)
    if unresolved:
        raise ValueError(f"Обнаружен цикл в составе. {cycle_path(unresolved)}.")
    return expanded


def read_stock(source):
    stock = {}
    for context, (part, physical, booked) in read_csv(source, "stock"):
        part = identifier(part, context, "sku")
        physical = quantity(physical, context, "on_hand")
        booked = quantity(booked, context, "committed")
        if part in stock:
            raise ValueError(f"{context}. Артикул «{part}» уже указан в остатках.")
        if booked > physical:
            raise ValueError(f"{context}. Занятое количество выше физического остатка.")
        stock[part] = physical, booked
    return stock


def order_queue(source, compositions):
    queue = []
    seen = set()
    for context, (order_id, bundle, amount, priority, created_at) in read_csv(source, "orders"):
        order_id = identifier(order_id, context, "order_id")
        bundle = identifier(bundle, context, "bundle")
        if order_id in seen:
            raise ValueError(f"{context}. Заказ «{order_id}» уже указан в очереди.")
        if bundle not in compositions:
            raise ValueError(f"{context}. Набор «{bundle}» отсутствует в спецификации.")
        seen.add(order_id)
        queue.append((quantity(priority, context, "priority", 1), registered_at(created_at, context),
                      order_id, bundle, quantity(amount, context, "qty", 1)))
    return sorted(queue)


def plan(sources):
    compositions = expand(bill_of_materials(sources["bom"]))
    stock = read_stock(sources["stock"])
    orders = order_queue(sources["orders"], compositions)
    if sum(len(compositions[bundle]) for _, _, _, bundle, _ in orders) > MAX_CHECKS:
        raise ValueError(f"В очереди больше {MAX_CHECKS} проверок компонентов. Уменьшите число заказов в одном расчёте.")
    available = {part: physical - booked for part, (physical, booked) in stock.items()}
    allocated = Counter()
    demand = Counter()
    results = []
    for priority, created_at, order_id, bundle, amount in orders:
        lines = []
        for part, units in sorted(compositions[bundle].items()):
            required = units * amount
            free = available.get(part, 0) - allocated[part]
            lines.append({"part": part, "required": required, "free": free, "missing": max(0, required - free)})
            demand[part] += required
        ready = all(line["missing"] == 0 for line in lines)
        if ready:
            for line in lines:
                allocated[line["part"]] += line["required"]
        results.append({"id": order_id, "bundle": bundle, "quantity": amount, "priority": priority,
                        "registered": created_at.isoformat(), "ready": ready, "lines": lines})

    summary = []
    for part, required in sorted(demand.items()):
        physical, booked = stock.get(part, (0, 0))
        initial = physical - booked
        summary.append({"part": part, "physical": physical, "booked": booked, "initial": initial,
                        "required": required, "allocated": allocated[part], "remaining": initial - allocated[part],
                        "missing": max(0, required - initial)})
    return {"orders": results, "summary": summary, "ready_count": sum(order["ready"] for order in results)}
