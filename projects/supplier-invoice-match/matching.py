"""Правила сверки заказа, приёмки и счёта."""
from collections import defaultdict
import csv
from decimal import Decimal
from io import StringIO
import re

REF = ("supplier", "order", "line")
ITEM = ("sku", "unit", "quantity")
PRICE = ("currency", "unit_price")
DOC = ("document", "document_line")
SCHEMAS = {
    "orders": (*REF, *ITEM, *PRICE),
    "receipts": (*DOC, *REF, *ITEM),
    "invoices": (*DOC, *REF, *ITEM, *PRICE),
}
LABELS = {"orders": "Заказы", "receipts": "Приёмки", "invoices": "Счета"}
MAX_BYTES = 225_000


def number(value, zero_allowed):
    if not re.fullmatch(r"[0-9]{1,12}(?:[.,][0-9]{1,4})?", value):
        raise ValueError("Введите число до 12 цифр и до 4 знаков после разделителя.")
    result = Decimal(value.replace(",", "."))
    if not zero_allowed and result <= 0:
        raise ValueError("Количество должно быть больше нуля.")
    return result


def read_rows(raw, source):
    label = LABELS[source]
    header = SCHEMAS[source]
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"{label}. Максимальный размер файла — 225 КБ.")
    raw = raw.removeprefix("\ufeff").strip()
    if not raw:
        if source != "orders":
            return []
        raise ValueError("Загрузите заказы поставщика.")
    separator = ";" if ";" in raw.splitlines()[0] else ","
    parser = csv.reader(StringIO(raw, newline=""), delimiter=separator, strict=True)
    records = []
    try:
        if tuple(field.strip() for field in next(parser, [])) != header:
            raise ValueError(f"{label}. Проверьте заголовок по шаблону.")
        for row in parser:
            if not any(field.strip() for field in row):
                continue
            fields = [field.strip() for field in row]
            if len(fields) != len(header) or any(
                not field or len(field) > 160 or any(ord(char) < 32 for char in field)
                for field in fields
            ):
                raise ValueError("Заполните все столбцы и проверьте длину полей.")
            record = dict(zip(header, fields))
            record["quantity"] = number(record["quantity"], zero_allowed=False)
            if "currency" in record:
                if not re.fullmatch(r"[A-Z]{3}", record["currency"]):
                    raise ValueError("Код валюты должен содержать три заглавные латинские буквы.")
                record["unit_price"] = number(record["unit_price"], zero_allowed=True)
            records.append(record)
            if len(records) > 2500:
                raise ValueError("В одном файле допускается до 2500 строк.")
    except (csv.Error, ValueError) as error:
        raise ValueError(f"{label}, строка {parser.line_num or 1}. {error}") from error
    if not records and source == "orders":
        raise ValueError("В файле заказов нужна хотя бы одна строка данных.")
    return records


def reference(row):
    return tuple(row[key] for key in REF)


def pointer(row, source):
    if source == "orders":
        return f"{row['supplier']} / {row['order']} / {row['line']}"
    return f"{row['supplier']} / {row['document']} / {row['document_line']}"


def decimal_text(value):
    return format(value.normalize(), "f")


def report(raw):
    data = {source: read_rows(raw[source], source) for source in SCHEMAS}
    issues = []
    blockers = set()

    def issue(code, source, row, detail, owner, blocking=True):
        key = reference(row)
        issues.append(dict(code=code, source=LABELS[source], document=pointer(row, source),
                           supplier=key[0], order=key[1], line=key[2],
                           detail=detail, owner=owner, blocking=blocking))
        if blocking:
            blockers.add(key)

    def unique(source):
        groups = defaultdict(list)
        for row in data[source]:
            key = reference(row) if source == "orders" else (row["supplier"], *(row[k] for k in DOC))
            groups[key].append(row)
        for variants in groups.values():
            first = variants[0]
            if any(row != first for row in variants[1:]):
                by_reference = {reference(row): row for row in variants}
                for row in by_reference.values():
                    issue("Дубль с расхождением", source, row, "Строки с одним ключом содержат разные данные. "
                          "Группа исключена из итогов.", "Владелец выгрузки")
                continue
            if len(variants) > 1:
                issue("Повтор строки", source, first, f"Найдено копий · {len(variants)}. Учтена одна строка.",
                      "Владелец выгрузки", blocking=False)
            yield first

    orders = {reference(row): row for row in unique("orders")}
    receipt_quantities, invoice_quantities = defaultdict(Decimal), defaultdict(Decimal)
    locations = defaultdict(list)
    for source, quantities in (("receipts", receipt_quantities), ("invoices", invoice_quantities)):
        for row in unique(source):
            key = reference(row)
            locations[key].append(f"{LABELS[source]} · {pointer(row, source)}")
            order = orders.get(key)
            if order is None:
                issue("Нет строки заказа", source, row, "Проверьте ссылку и поставщика.",
                      "Закупки")
                continue
            wrong = [label for field, label in (("sku", "артикул"), ("unit", "единица"))
                     if row[field] != order[field]]
            if source == "invoices" and row["currency"] != order["currency"]:
                wrong.append("валюта")
            if wrong:
                issue("Данные позиции расходятся", source, row, "Отличаются " + ", ".join(wrong)
                      + ". Строка исключена из итогов.", "Склад" if source == "receipts" else "Закупки")
                continue
            quantities[key] += row["quantity"]
            if source == "invoices" and row["unit_price"] != order["unit_price"]:
                issue("Цена отличается", source, row, f"В заказе {decimal_text(order['unit_price'])}, "
                      f"в счёте {decimal_text(row['unit_price'])} {order['currency']}.", "Закупки")

    rows = []
    for key, order in orders.items():
        ordered, received, invoiced = order["quantity"], receipt_quantities[key], invoice_quantities[key]
        if received > ordered:
            issue("Принято сверх заказа", "orders", order,
                  f"Лишнее количество · {decimal_text(received - ordered)}.", "Склад")
        if invoiced > received:
            issue("Счёт сверх приёмки", "orders", order,
                  f"Количество без приёмки · {decimal_text(invoiced - received)}.", "Склад и закупки")
        if invoiced > ordered:
            issue("Счёт сверх заказа", "orders", order,
                  f"Количество сверх заказа · {decimal_text(invoiced - ordered)}.", "Закупки")
        if key in blockers:
            status = "Требует проверки"
        elif not received:
            status = "Ожидает приёмку"
        elif not invoiced:
            status = "Ожидает счёт"
        else:
            status = "Сверено" if invoiced == ordered else "Сверено частично"
        rows.append(dict(supplier=key[0], order=key[1], line=key[2], sku=order["sku"], unit=order["unit"],
                         ordered=decimal_text(ordered), received=decimal_text(received),
                         invoiced=decimal_text(invoiced), status=status,
                         documents=locations[key]))
    return dict(rows=rows, issues=issues, blocking=sum(i["blocking"] for i in issues))
