"""Хранилище отгрузок, заявок и журнала решений."""
from contextlib import closing, contextmanager
import csv
from datetime import datetime, timezone
from io import StringIO
import re
import sqlite3

HEADER = ("order_id", "line_id", "sku", "shipped", "external_returned")
STATUSES = {
    "pending": "На проверке",
    "approved": "Согласована",
    "received": "Принята",
    "rejected": "Отклонена",
    "cancelled": "Отменена",
}
TRANSITIONS = {
    "approve": ({"pending"}, "approved"),
    "receive": ({"approved"}, "received"),
    "reject": ({"pending"}, "rejected"),
    "cancel": ({"pending", "approved"}, "cancelled"),
}
IDENTIFIER = re.compile(r"[\w][\w.-]{0,59}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS shipments (
    order_id TEXT NOT NULL, line_id TEXT NOT NULL, sku TEXT NOT NULL,
    shipped INTEGER NOT NULL CHECK (shipped > 0),
    external_returned INTEGER NOT NULL CHECK (external_returned BETWEEN 0 AND shipped),
    PRIMARY KEY (order_id, line_id)
);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY, order_id TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'received', 'rejected', 'cancelled')),
    UNIQUE (id, order_id)
);
CREATE TABLE IF NOT EXISTS request_lines (
    request_id INTEGER NOT NULL, order_id TEXT NOT NULL, line_id TEXT NOT NULL,
    requested INTEGER NOT NULL CHECK (requested > 0),
    received INTEGER CHECK (received BETWEEN 0 AND requested),
    PRIMARY KEY (request_id, line_id),
    FOREIGN KEY (request_id, order_id) REFERENCES requests(id, order_id),
    FOREIGN KEY (order_id, line_id) REFERENCES shipments(order_id, line_id)
);
CREATE INDEX IF NOT EXISTS request_line_shipment ON request_lines(order_id, line_id);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES requests(id),
    status TEXT NOT NULL, note TEXT NOT NULL, moment TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_request ON audit(request_id);
CREATE VIEW IF NOT EXISTS balances AS
SELECT s.*, COALESCE(used.reserved, 0) AS reserved, COALESCE(used.accepted, 0) AS accepted,
       s.shipped - s.external_returned - COALESCE(used.reserved, 0) - COALESCE(used.accepted, 0) AS available
FROM shipments AS s
LEFT JOIN (
    SELECT l.order_id, l.line_id,
           SUM(CASE WHEN r.status = 'approved' THEN l.requested ELSE 0 END) AS reserved,
           SUM(CASE WHEN r.status = 'received' THEN l.received ELSE 0 END) AS accepted
    FROM request_lines AS l JOIN requests AS r ON r.id = l.request_id
    WHERE r.status IN ('approved', 'received')
    GROUP BY l.order_id, l.line_id
) AS used USING (order_id, line_id);
"""


class RuleError(ValueError):
    """Проверка бизнес-правила с сообщением для оператора."""


class Conflict(RuleError):
    """Текущее состояние не допускает операцию."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def identifier(value, label):
    if not IDENTIFIER.fullmatch(value):
        raise RuleError(f"{label}. Укажите от 1 до 60 букв, цифр или знаков _-. Начните с буквы, цифры или _.")
    return value


def units(value, label, minimum=0, maximum=1_000_000):
    if not re.fullmatch(r"[0-9]{1,7}", value) or not minimum <= int(value) <= maximum:
        raise RuleError(f"{label}. Требуется целое число от {minimum} до {maximum}.")
    return int(value)


def description(value, label, required=True):
    value = value.strip()
    if len(value) > 400 or (required and not value) or "\0" in value:
        raise RuleError(f"{label}. Введите {'от 1 до' if required else 'до'} 400 символов.")
    return value


def parse_shipments(raw):
    try:
        contents = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise RuleError("Сохраните CSV в кодировке UTF-8.") from error
    header = contents.partition("\n")[0]
    delimiter = ";" if ";" in header and "," not in header else ","
    rows = csv.reader(StringIO(contents, newline=""), delimiter=delimiter, strict=True)
    parsed = {}
    try:
        if tuple(value.strip() for value in next(rows, [])) != HEADER:
            raise RuleError(f"Ожидаемые столбцы по порядку — {', '.join(HEADER)}.")
        while True:
            line = rows.line_num + 1
            row = next(rows, None)
            if row is None:
                break
            if not row:
                continue
            label = f"Строка {line}"
            if len(row) != 5:
                raise RuleError(f"{label}. Требуется пять столбцов.")
            if len(parsed) >= 3000:
                raise RuleError("В одной выгрузке допускается до 3 000 позиций.")
            order, position, sku = (identifier(value.strip(), label) for value in row[:3])
            shipped = units(row[3].strip(), f"{label}, отгружено", minimum=1)
            returned = units(row[4].strip(), f"{label}, возвращено", maximum=shipped)
            if (order, position) in parsed:
                raise RuleError(f"{label}. Позиция «{order} / {position}» уже есть в этом файле.")
            parsed[order, position] = (line, sku, shipped, returned)
    except csv.Error as error:
        raise RuleError(f"Строка {rows.line_num}. Проверьте разделитель и кавычки CSV.") from error
    if not parsed:
        raise RuleError("Добавьте хотя бы одну отгруженную позицию.")
    return parsed


class Ledger:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)

    @contextmanager
    def session(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def import_shipments(self, raw):
        parsed = parse_shipments(raw)
        added = 0
        with self.session(write=True) as db:
            for (order, position), (line, sku, shipped, returned) in parsed.items():
                current = db.execute(
                    "SELECT sku, shipped, external_returned FROM shipments WHERE order_id = ? AND line_id = ?",
                    (order, position),
                ).fetchone()
                if current is None:
                    db.execute("INSERT INTO shipments VALUES (?, ?, ?, ?, ?)", (order, position, sku, shipped, returned))
                    added += 1
                elif tuple(current) != (sku, shipped, returned):
                    raise Conflict(f"Строка {line}. Позиция «{order} / {position}» уже загружена с другими значениями.")
        return added, len(parsed) - added

    def dashboard(self, order, status):
        conditions = []
        values = []
        if order:
            conditions.append("order_id = ?")
            values.append(order)
        if status:
            conditions.append("status = ?")
            values.append(status)
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        with self.session() as db:
            orders = db.execute("SELECT DISTINCT order_id FROM shipments ORDER BY order_id LIMIT 15").fetchall()
            requests = db.execute(f"SELECT * FROM requests {where} ORDER BY id DESC LIMIT 50", values).fetchall()
            lines = db.execute("SELECT * FROM balances WHERE order_id = ? ORDER BY line_id", (order,)).fetchall() if order else []
            return orders, requests, lines

    def new_request(self, order, reason, amounts):
        reason = description(reason, "Причина возврата")
        if not amounts:
            raise RuleError("Укажите количество хотя бы по одной позиции.")
        if len(amounts) > 30:
            raise RuleError("Одна заявка может содержать до 30 позиций.")
        with self.session(write=True) as db:
            limits = db.execute(
                "SELECT line_id, shipped - external_returned AS maximum FROM shipments WHERE order_id = ?", (order,)
            ).fetchall()
            maximum = {row["line_id"]: row["maximum"] for row in limits}
            for position, amount in amounts.items():
                if position not in maximum:
                    raise RuleError(f"Позиция «{position}» отсутствует в заказе.")
                if not 0 < amount <= maximum[position]:
                    raise RuleError(f"Позиция «{position}». Запрошенное количество превышает исходный лимит {maximum[position]}.")
            moment = now()
            cursor = db.execute(
                "INSERT INTO requests (order_id, reason, created_at, status) VALUES (?, ?, ?, 'pending')", (order, reason, moment)
            )
            request_id = cursor.lastrowid
            db.executemany("INSERT INTO request_lines VALUES (?, ?, ?, ?, NULL)",
                           ((request_id, order, position, amount) for position, amount in amounts.items()))
            db.execute("INSERT INTO audit (request_id, status, note, moment) VALUES (?, 'pending', ?, ?)",
                       (request_id, reason, moment))
        return request_id

    def details(self, request_id):
        with self.session() as db:
            request = db.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()
            if request is None:
                return None
            lines = db.execute(
                """SELECT l.*, b.sku, b.shipped, b.external_returned, b.accepted, b.reserved, b.available
                   FROM request_lines AS l JOIN balances AS b USING (order_id, line_id)
                   WHERE l.request_id = ? ORDER BY l.line_id""", (request_id,)
            ).fetchall()
            history = db.execute("SELECT * FROM audit WHERE request_id = ? ORDER BY id", (request_id,)).fetchall()
            return request, lines, history

    def transition(self, request_id, action, note="", amounts=None):
        allowed, target = TRANSITIONS[action]
        with self.session(write=True) as db:
            request = db.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()
            if request is None:
                raise LookupError
            if request["status"] not in allowed:
                raise Conflict(f"Статус заявки сейчас — «{STATUSES[request['status']]}». Обновите страницу заявки.")
            note = description(note, "Комментарий", required=action in {"reject", "cancel"})
            if action == "approve":
                shortages = db.execute(
                    """SELECT l.line_id, l.requested, b.available FROM request_lines AS l
                       JOIN balances AS b USING (order_id, line_id)
                       WHERE l.request_id = ? AND l.requested > b.available ORDER BY l.line_id""", (request_id,)
                ).fetchall()
                if shortages:
                    reasons = ", ".join(f"{row['line_id']} (нужно {row['requested']}, доступно {row['available']})" for row in shortages)
                    raise Conflict(f"Недостаточно доступных единиц. {reasons}.")
            elif action == "receive":
                lines = db.execute("SELECT line_id, requested FROM request_lines WHERE request_id = ?", (request_id,)).fetchall()
                fields = {line["line_id"] for line in lines}
                if amounts is None or fields != amounts.keys():
                    raise RuleError("Заполните фактическое количество по всем строкам.")
                received = []
                for line in lines:
                    key = line["line_id"]
                    received.append((units(amounts[key], f"Позиция «{key}»", maximum=line["requested"]), request_id, key))
                if not any(row[0] for row in received):
                    raise RuleError("Для приёмки укажите хотя бы одну полученную единицу.")
                db.executemany("UPDATE request_lines SET received = ? WHERE request_id = ? AND line_id = ?", received)
            db.execute("UPDATE requests SET status = ? WHERE id = ?", (target, request_id))
            db.execute("INSERT INTO audit (request_id, status, note, moment) VALUES (?, ?, ?, ?)",
                       (request_id, target, note, now()))

    def registry(self):
        with self.session() as db:
            yield from db.execute(
                """SELECT r.id, b.order_id, b.line_id, b.sku, r.status, l.requested, l.received,
                          b.available, r.created_at,
                          (SELECT moment FROM audit WHERE request_id = r.id ORDER BY id DESC LIMIT 1) AS last_event
                   FROM requests AS r JOIN request_lines AS l ON l.request_id = r.id
                   JOIN balances AS b ON b.order_id = l.order_id AND b.line_id = l.line_id
                   ORDER BY r.id, b.line_id"""
            )
