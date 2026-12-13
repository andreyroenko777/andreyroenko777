"""Восстановление статусов доставки на выбранный момент."""
from collections import defaultdict
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from io import StringIO
from itertools import groupby
import re

LABELS = {
    "CREATED": "Создано", "ACCEPTED": "Принято перевозчиком", "IN_TRANSIT": "В пути",
    "OUT_FOR_DELIVERY": "У курьера", "DELIVERED": "Доставлено",
    "RETURNED": "Возвращено", "CANCELLED": "Отменено",
}
FORWARD = ("CREATED", "ACCEPTED", "IN_TRANSIT", "OUT_FOR_DELIVERY", "DELIVERED")
TERMINAL = {"DELIVERED", "RETURNED", "CANCELLED"}
SCHEMAS = {
    "orders": ("order_id", "carrier", "tracking", "shop_state"),
    "events": ("carrier", "tracking", "event_id", "code", "occurred_at", "received_at"),
    "mapping": ("carrier", "code", "state"),
}
FILE_NAMES = {"orders": "Заказы", "events": "События", "mapping": "Коды"}
MAX_BYTES = 225_000


@dataclass(frozen=True)
class Event:
    carrier: str
    tracking: str
    event_id: str
    code: str
    occurred: datetime
    received: datetime

    @property
    def shipment(self):
        return self.carrier, self.tracking


def moment(value):
    pattern = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})"
    if re.fullmatch(pattern, value):
        try:
            return datetime.fromisoformat(value).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    raise ValueError(f"Укажите дату и время с часовым поясом ISO 8601. Получено «{value}».")


def read_rows(raw, source):
    label = FILE_NAMES[source]
    header = SCHEMAS[source]
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"{label}. Максимальный размер файла — 225 КБ.")
    raw = raw.removeprefix("\ufeff").strip()
    if not raw:
        if source != "orders":
            return []
        raise ValueError("Добавьте выгрузку заказов.")
    delimiter = ";" if ";" in raw.splitlines()[0] else ","
    reader = csv.reader(StringIO(raw, newline=""), delimiter=delimiter, strict=True)
    records = []
    try:
        if tuple(item.strip() for item in next(reader, [])) != header:
            raise ValueError("Заголовок должен совпадать с шаблоном.")
        for row in reader:
            if not any(item.strip() for item in row):
                continue
            fields = [item.strip() for item in row]
            if len(fields) != len(header) or any(
                not value or len(value) > 160 or any(ord(char) < 32 for char in value) for value in fields
            ):
                raise ValueError("Заполните все столбцы и проверьте длину полей.")
            records.append(dict(zip(header, fields)))
            if len(records) > 2000:
                raise ValueError("В одном файле допускается до 2000 строк.")
    except (csv.Error, ValueError) as error:
        raise ValueError(f"{label}, строка {reader.line_num or 1}. {error}") from error
    if source == "orders" and not records:
        raise ValueError("В выгрузке заказов нужна хотя бы одна строка.")
    return records


def share_state(current, incoming):
    if incoming == current:
        return True, "Статус подтверждён", None
    if current in TERMINAL:
        return False, "Переход отклонён", "Конечный статус уже зафиксирован."
    if incoming == "CANCELLED" and current in {"CREATED", "ACCEPTED"}:
        return True, "Статус обновлён", None
    if incoming == "RETURNED" and current in {"ACCEPTED", "IN_TRANSIT", "OUT_FOR_DELIVERY"}:
        return True, "Статус обновлён", None
    if incoming not in FORWARD or FORWARD.index(incoming) <= FORWARD.index(current):
        return False, "Переход отклонён", "В модели нет такого перехода."
    gap = FORWARD[FORWARD.index(current) + 1:FORWARD.index(incoming)]
    return True, "Статус обновлён", ", ".join(LABELS[state] for state in gap) if gap else None


def analyze(raw, cutoff_text):
    cutoff = moment(cutoff_text)
    orders, mappings = {}, {}
    for row in read_rows(raw["orders"], "orders"):
        key = row["carrier"], row["tracking"]
        if row["shop_state"] not in LABELS:
            raise ValueError(f"Заказы. Неизвестный статус магазина у «{row['order_id']}».")
        if key in orders:
            raise ValueError(f"Заказы. Отправление «{row['tracking']}» у «{row['carrier']}» повторяется.")
        orders[key] = row
    for row in read_rows(raw["mapping"], "mapping"):
        key = row["carrier"], row["code"]
        if row["state"] not in LABELS or key in mappings:
            raise ValueError(f"Коды. Проверьте состояние и уникальность кода «{row['code']}».")
        mappings[key] = row["state"]

    concerns, trace, groups = [], [], defaultdict(list)
    excluded = 0

    def concern(key, event_id, name, detail, owner):
        concerns.append(dict(carrier=key[0], tracking=key[1], event_id=event_id,
                             name=name, detail=detail, owner=owner))

    def record(event, decision):
        trace.append(dict(carrier=event.carrier, tracking=event.tracking, event_id=event.event_id,
                          code=event.code, occurred=event.occurred.isoformat(),
                          received=event.received.isoformat(), decision=decision))

    for row in read_rows(raw["events"], "events"):
        occurred, received = moment(row["occurred_at"]), moment(row["received_at"])
        if received < occurred:
            raise ValueError(f"События. «{row['event_id']}» получено раньше времени события.")
        event = Event(row["carrier"], row["tracking"], row["event_id"], row["code"], occurred, received)
        if received <= cutoff:
            groups[event.carrier, event.event_id].append(event)
        else:
            excluded += 1
            record(event, "Получено после отсечки")

    accepted = defaultdict(list)
    for versions in groups.values():
        versions.sort(key=lambda event: event.received)
        first = versions[0]
        if len({(event.tracking, event.code, event.occurred) for event in versions}) > 1:
            for key in dict.fromkeys(event.shipment for event in versions):
                concern(key, first.event_id, "Конфликт версий события",
                        "Один ID содержит разные данные. Все версии исключены.", "Перевозчик")
            for event in versions:
                record(event, "Конфликт ID")
            continue
        if len(versions) > 1:
            concern(first.shipment, first.event_id, "Повтор события",
                    f"Получено копий · {len(versions)}. Учтена первая.", "Интеграции")
            for event in versions[1:]:
                record(event, "Повтор")
        if first.shipment not in orders:
            concern(first.shipment, first.event_id, "Отправление не найдено",
                    "Проверьте связку перевозчика и трек-номера.", "Логистика")
            record(first, "Отправление не найдено")
            continue
        state = mappings.get((first.carrier, first.code), first.code)
        if state not in LABELS:
            concern(first.shipment, first.event_id, "Неизвестный код",
                    f"Добавьте соответствие для кода «{first.code}».", "Интеграции")
            record(first, "Код не распознан")
            continue
        accepted[first.shipment].append((first, state))

    rows = []
    for key, order in orders.items():
        events = accepted[key]
        latest = None
        for _, arrivals in groupby(sorted(events, key=lambda pair: pair[0].received),
                                   key=lambda pair: pair[0].received):
            batch = list(arrivals)
            for event, _ in batch:
                if latest is not None and event.occurred < latest:
                    concern(key, event.event_id, "Позднее получение",
                            "К этому моменту уже поступило более позднее событие.", "Интеграции")
            newest = max(event.occurred for event, _ in batch)
            latest = max(latest, newest) if latest is not None else newest

        current = "CREATED"
        for _, simultaneous in groupby(sorted(events, key=lambda pair: (pair[0].occurred, pair[0].event_id)),
                                       key=lambda pair: pair[0].occurred):
            batch = list(simultaneous)
            if len({state for _, state in batch}) > 1:
                for event, _ in batch:
                    concern(key, event.event_id, "Несовместимые статусы в один момент",
                            "Перевозчик должен уточнить последовательность.", "Перевозчик")
                    record(event, "Порядок не определён")
                continue
            next_state = batch[0][1]
            applied, decision, hint = share_state(current, next_state)
            if hint:
                concern(key, batch[0][0].event_id, "Пропущены этапы" if applied else "Недопустимый переход",
                        f"Ожидались этапы · {hint}." if applied else hint, "Перевозчик")
            if applied:
                current = next_state
            for event, _ in batch:
                record(event, decision)
        if not events:
            concern(key, "", "Нет пригодных событий", "Проверьте выгрузку к выбранному моменту.", "Логистика")
        if current != order["shop_state"]:
            concern(key, "", "Статусы расходятся",
                    f"В магазине «{LABELS[order['shop_state']]}», по событиям «{LABELS[current]}».", "Интеграции")
        rows.append(dict(order_id=order["order_id"], carrier=key[0], tracking=key[1],
                         shop=LABELS[order["shop_state"]], reconstructed=LABELS[current]))
    trace.sort(key=lambda row: (row["carrier"], row["tracking"], row["occurred"], row["received"], row["event_id"]))
    return dict(rows=rows, issues=concerns, trace=trace, cutoff=cutoff.isoformat(), excluded=excluded)
