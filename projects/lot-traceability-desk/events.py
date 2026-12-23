"""Контракт импорта и правила воспроизведения складских операций."""
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from io import StringIO
import json
import re

HEADER = ("event_id", "occurred_at", "operation", "sku", "quantity", "source_lot",
          "source_location", "target_lot", "target_location", "reference")
MAX_FILE = 2 * 1024 * 1024
MAX_ROWS = 8000
OPERATIONS = {
    "приход": "receipt",
    "перемещение": "transfer",
    "переупаковка": "repack",
    "отгрузка": "shipment",
}
LABELS = {value: key.capitalize() for key, value in OPERATIONS.items()}
IDENTIFIER = re.compile(r"[\w][\w.-]{0,59}")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)")


class RuleError(ValueError):
    """Сообщение о нарушении правила складского учёта."""


class Conflict(RuleError):
    """Операция конфликтует с текущим состоянием реестра."""


def code(value, label, *, optional=False):
    if (optional and not value) or IDENTIFIER.fullmatch(value):
        return value
    raise RuleError(f"{label}. Укажите от 1 до 60 букв, цифр или знаков _-. Начните с буквы, цифры или _.")


def note(value, label):
    value = value.strip()
    if not value or len(value) > 500 or "\0" in value:
        raise RuleError(f"{label}. Введите от 1 до 500 символов.")
    return value


def utc_timestamp(value, label):
    try:
        if not TIME.fullmatch(value):
            raise ValueError
        return datetime.fromisoformat(value).astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError) as error:
        raise RuleError(f"{label}. Укажите дату и время с поясом, например 2026-12-01T10:00:00+03:00.") from error


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True, order=True)
class Leg:
    source: str
    source_location: str
    target: str
    target_location: str
    quantity: int

    @property
    def route(self):
        return self.source, self.source_location, self.target, self.target_location


@dataclass(frozen=True)
class Event:
    id: str
    occurred: str
    kind: str
    sku: str
    reference: str
    legs: tuple[Leg, ...]
    line: int

    @property
    def order_key(self):
        return self.occurred, self.id

    def snapshot(self):
        data = (self.occurred, self.kind, self.sku, self.reference,
                [(leg.route, leg.quantity) for leg in self.legs])
        return json.dumps(data, ensure_ascii=False)


def event_rows(reader):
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
            raise RuleError(f"Допустимо не больше {MAX_ROWS} строк в одном файле.")
        if len(row) != len(HEADER):
            raise RuleError(f"Строка {line}. Проверьте число столбцов.")
        yield line, [value.strip() for value in row]


def parse_events(raw):
    if len(raw) > MAX_FILE:
        raise RuleError("Размер файла превышает 2 МиБ.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise RuleError("Сохраните CSV в UTF-8.") from error
    header = text.partition("\n")[0]
    delimiter = ";" if ";" in header and "," not in header else ","
    reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter, strict=True)

    groups = {}
    legs = defaultdict(dict)
    try:
        if tuple(value.strip() for value in next(reader, [])) != HEADER:
            raise RuleError(f"Скопируйте заголовок из шаблона. Ожидается {', '.join(HEADER)}.")
        for line, row in event_rows(reader):
            event_id, occurred, operation, sku, quantity, source, src_location, target, dst_location, ref = row
            label = f"Строка {line}"
            event_id = code(event_id, f"{label}, событие")
            occurred = utc_timestamp(occurred, label)
            kind = OPERATIONS.get(operation.lower())
            if kind is None:
                raise RuleError(f"{label}. Операция должна быть приходом, перемещением, переупаковкой или отгрузкой.")
            sku = code(sku, f"{label}, артикул")
            ref = code(ref, f"{label}, документ")
            if not re.fullmatch(r"[0-9]{1,7}", quantity) or not 1 <= int(quantity) <= 1_000_000:
                raise RuleError(f"{label}. Количество должно быть целым числом от 1 до 1000000.")
            for value, name in ((source, "партия-источник"), (src_location, "склад-источник"),
                                (target, "целевая партия"), (dst_location, "целевой склад")):
                code(value, f"{label}, {name}", optional=True)
            if bool(source) != bool(src_location) or bool(target) != bool(dst_location):
                raise RuleError(f"{label}. Заполните партию вместе с её складом.")
            if (bool(source), bool(target)) != (kind != "receipt", kind != "shipment"):
                raise RuleError(f"{label}. Проверьте источник и назначение для этой операции.")
            if kind == "transfer" and (source != target or src_location == dst_location):
                raise RuleError(f"{label}. Перемещение сохраняет партию и меняет склад.")
            meta = (occurred, kind, sku, ref)
            previous = groups.setdefault(event_id, (meta, line))
            if previous[0] != meta:
                raise RuleError(f"{label}. У строк события «{event_id}» различаются дата, операция, артикул или документ.")
            leg = Leg(source, src_location, target, dst_location, int(quantity))
            if leg.route in legs[event_id]:
                raise RuleError(f"{label}. Строка движения повторяет маршрут в событии «{event_id}». Сложите количества в одной строке.")
            legs[event_id][leg.route] = leg
    except csv.Error as error:
        raise RuleError(f"Строка {reader.line_num}. Проверьте структуру CSV.") from error
    if not groups:
        raise RuleError("Выгрузка не содержит операций.")
    events = [Event(event_id, *meta, tuple(sorted(legs[event_id].values())), line)
              for event_id, (meta, line) in groups.items()]
    return sorted(events, key=lambda event: event.order_key)


def apply_event(db, item, actor):
    label = f"Событие «{item.id}», строка {item.line}"
    required = Counter()
    produced = Counter()
    sources = {leg.source for leg in item.legs if leg.source}
    targets = {leg.target for leg in item.legs if leg.target}
    for leg in item.legs:
        if leg.source:
            required[leg.source, leg.source_location] += leg.quantity
        if leg.target:
            produced[leg.target, leg.target_location] += leg.quantity

    if item.kind in {"receipt", "repack"}:
        for target in sorted(targets):
            if db.execute("SELECT 1 FROM lots WHERE lot = ?", (target,)).fetchone():
                raise Conflict(f"{label}. Партия «{target}» уже создана другим событием.")
    for source in sorted(sources):
        row = db.execute("SELECT sku FROM lots WHERE lot = ?", (source,)).fetchone()
        if row is None or row["sku"] != item.sku:
            raise Conflict(f"{label}. У партии «{source}» отсутствует нужный артикул «{item.sku}».")
        if item.kind in {"shipment", "repack"}:
            hold = db.execute(
                """SELECT i.id FROM incident_lots AS l JOIN incidents AS i ON i.id = l.incident_id
                   WHERE l.lot = ? AND i.status = 'open' ORDER BY i.id LIMIT 1""", (source,),
            ).fetchone()
            if hold:
                raise Conflict(f"{label}. Партия «{source}» в карантине по инциденту №{hold['id']}.")
    for (lot, location), quantity in sorted(required.items()):
        row = db.execute("SELECT quantity FROM stock WHERE lot = ? AND location = ?", (lot, location)).fetchone()
        available = row["quantity"] if row else 0
        if available < quantity:
            raise Conflict(f"{label}. Партия «{lot}» на складе «{location}». Нужно {quantity}, доступно {available}.")

    db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
               (item.id, item.occurred, item.kind, item.sku, item.reference, item.snapshot(), actor, now()))
    if item.kind in {"receipt", "repack"}:
        db.executemany("INSERT INTO lots VALUES (?, ?, ?)", ((lot, item.sku, item.id) for lot in sorted(targets)))
    db.executemany(
        "INSERT INTO movements VALUES (?, ?, ?, ?, ?, ?, ?)",
        ((item.id, index, *leg.route, leg.quantity) for index, leg in enumerate(item.legs, start=1)),
    )
    if item.kind == "repack":
        edges = sorted({(leg.source, leg.target) for leg in item.legs})
        db.executemany("INSERT INTO edges VALUES (?, ?, ?)", ((source, target, item.id) for source, target in edges))
    for (lot, location), quantity in required.items():
        db.execute("UPDATE stock SET quantity = quantity - ? WHERE lot = ? AND location = ?", (quantity, lot, location))
    for (lot, location), quantity in produced.items():
        db.execute(
            """INSERT INTO stock VALUES (?, ?, ?) ON CONFLICT(lot, location)
               DO UPDATE SET quantity = stock.quantity + excluded.quantity""",
            (lot, location, quantity),
        )


def import_events(db, events, actor):
    last = db.execute("SELECT occurred, id FROM events ORDER BY occurred DESC, id DESC LIMIT 1").fetchone()
    latest = tuple(last) if last else ("", "")
    added = 0
    for item in events:
        previous = db.execute("SELECT payload FROM events WHERE id = ?", (item.id,)).fetchone()
        if previous is not None:
            if previous["payload"] != item.snapshot():
                raise Conflict(f"Событие «{item.id}», строка {item.line}, уже зарегистрировано с другим содержимым.")
            continue
        if item.order_key <= latest:
            raise Conflict(f"Событие «{item.id}», строка {item.line}, раньше последней операции «{latest[1]}».")
        apply_event(db, item, actor)
        latest = item.order_key
        added += 1
    return added, len(events) - added
