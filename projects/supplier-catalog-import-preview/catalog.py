"""Предпросмотр полного набора изменений каталога."""
from collections import defaultdict
import csv
from dataclasses import dataclass
from decimal import Decimal
from io import StringIO
import re

HEADER = ("supplier", "sku", "name", "category", "barcode", "price")
FIELDS = {"name": "Название", "category": "Категория", "barcode": "Штрихкод", "price": "Цена"}
STATUSES = ("Добавление", "Изменение", "Совпадение", "Требует проверки", "Вне выгрузки")
MAX_BYTES = 225_000


@dataclass(frozen=True)
class Product:
    name: str
    category: str
    barcode: str
    price: Decimal


@dataclass(frozen=True)
class Entry:
    key: tuple[str, str]
    line: int
    values: tuple[str, ...]


def read_entries(raw, label):
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"{label}. Максимальный размер файла — 225 КБ.")
    raw = raw.removeprefix("\ufeff").strip()
    if not raw:
        raise ValueError(f"{label}. Загрузите CSV или пустой шаблон с заголовком.")
    separator = ";" if ";" in raw.splitlines()[0] else ","
    reader = csv.reader(StringIO(raw, newline=""), delimiter=separator, strict=True)
    records = []
    try:
        if tuple(item.strip() for item in next(reader, [])) != HEADER:
            raise ValueError("Заголовок должен совпадать с шаблоном CSV.")
        for row in reader:
            if not any(item.strip() for item in row):
                continue
            if len(row) != len(HEADER):
                raise ValueError("Проверьте количество полей.")
            supplier, sku, *values = (item.strip() for item in row)
            records.append(Entry((supplier, sku), reader.line_num, tuple(values)))
            if len(records) > 1500:
                raise ValueError("Добавьте до 1500 строк на файл.")
    except (csv.Error, ValueError) as error:
        raise ValueError(f"{label}, строка {reader.line_num or 1}. {error}") from error
    return records


def valid_text(value):
    return 1 <= len(value) <= 140 and not any(ord(char) < 32 for char in value)


def parse_product(entry):
    name, category, barcode, price = entry.values
    if not valid_text(name) or not valid_text(category):
        raise ValueError("Заполните название и категорию, до 140 символов.")
    if barcode and not re.fullmatch(r"[0-9]{8,14}", barcode):
        raise ValueError("Штрихкод должен быть пустым или содержать от 8 до 14 цифр.")
    if not re.fullmatch(r"[0-9]{1,10}(?:[.,][0-9]{1,2})?", price):
        raise ValueError("Введите неотрицательную цену с точностью до двух знаков.")
    return Product(name, category, barcode, Decimal(price.replace(",", ".")))


def formatted(product, field):
    if product is None:
        return ""
    value = getattr(product, field)
    return format(value, ".2f") if isinstance(value, Decimal) else value


def barcode_groups(catalog):
    owners = defaultdict(list)
    for key, product in catalog.items():
        if product.barcode:
            owners[product.barcode].append(key)
    return owners


def text_key(key):
    return f"{key[0]} / {key[1]}"


def read_baseline(entries):
    catalog = {}
    for entry in entries:
        try:
            if not all(map(valid_text, entry.key)) or entry.key in catalog:
                raise ValueError("Поставщик и код позиции должны быть заполнены, ключ должен быть уникальным.")
            catalog[entry.key] = parse_product(entry)
        except ValueError as error:
            raise ValueError(f"Действующий каталог, строка {entry.line}. {error}") from error
    for barcode, keys in sorted(barcode_groups(catalog).items()):
        if len(keys) > 1:
            raise ValueError(f"Действующий каталог уже содержит повтор штрихкода {barcode}.")
    return catalog


def compare(current_csv, proposed_csv):
    baseline = read_baseline(read_entries(current_csv, "Действующий каталог"))
    incoming = read_entries(proposed_csv, "Выгрузка поставщика")
    groups, rows = defaultdict(list), []
    for entry in incoming:
        if not all(map(valid_text, entry.key)):
            display_key = tuple(value if valid_text(value) else "—" for value in entry.key)
            rows.append(dict(supplier=display_key[0], sku=display_key[1], lines=str(entry.line),
                             status="Требует проверки", changes=[],
                             note="Заполните поставщика и код позиции, до 140 символов."))
        else:
            groups[entry.key].append(entry)

    products, errors, notes = {}, {}, {}
    for key, entries in groups.items():
        versions = set()
        for entry in entries:
            try:
                versions.add(parse_product(entry))
            except ValueError as error:
                errors.setdefault(key, set()).add(str(error))
        if len(versions) > 1:
            errors.setdefault(key, set()).add("Один ключ содержит разные данные. Уточните исходные строки.")
        if key not in errors:
            products[key] = versions.pop()
            if len(entries) > 1:
                notes[key] = f"Совпадающих строк · {len(entries)}. Использована одна."

    pending = {key: item for key, item in products.items() if baseline.get(key) != item}
    # При исключении обновления восстанавливается прежний штрихкод. Это может открыть новый конфликт.
    while pending:
        rejected = {}
        for barcode, keys in sorted(barcode_groups({**baseline, **pending}).items()):
            if len(keys) < 2:
                continue
            owners = ", ".join(text_key(key) for key in sorted(keys)[:4])
            if len(keys) > 4:
                owners += f" и ещё {len(keys) - 4}"
            for key in keys:
                if key in pending:
                    rejected[key] = f"Штрихкод {barcode} занят несколькими позициями · {owners}."
        if not rejected:
            break
        for key, message in rejected.items():
            errors.setdefault(key, set()).add(message)
            del pending[key]

    for key in sorted(baseline.keys() | groups.keys()):
        before, after = baseline.get(key), products.get(key)
        if key in errors:
            status = "Требует проверки"
        elif key not in groups:
            status = "Вне выгрузки"
        elif key in pending:
            status = "Добавление" if before is None else "Изменение"
        else:
            status = "Совпадение"
        changes = [dict(field=label, before=formatted(before, field), after=formatted(after, field))
                   for field, label in FIELDS.items()
                   if after is not None and formatted(before, field) != formatted(after, field)]
        reason = " ".join(sorted(errors.get(key, ())))
        if key in notes:
            reason = " ".join(filter(None, (reason, notes[key])))
        rows.append(dict(supplier=key[0], sku=key[1],
                         lines=", ".join(str(entry.line) for entry in groups.get(key, ())),
                         status=status, changes=changes, note=reason))
    counts = {status: sum(row["status"] == status for row in rows) for status in STATUSES}
    return dict(rows=rows, counts=counts)
