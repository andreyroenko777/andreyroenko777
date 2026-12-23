"""Транзакции склада, поиск происхождения и журнал карантина."""
from contextlib import closing, contextmanager
import sqlite3

from werkzeug.security import generate_password_hash

from events import Conflict, RuleError, code, import_events, note, now, parse_events

ROLES = {"admin": "Администратор", "warehouse": "Склад", "quality": "Контроль качества"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY, password TEXT NOT NULL, role TEXT NOT NULL, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, occurred TEXT NOT NULL, kind TEXT NOT NULL, sku TEXT NOT NULL,
    reference TEXT NOT NULL, payload TEXT NOT NULL, actor TEXT NOT NULL REFERENCES users(username),
    imported_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_order ON events(occurred, id);
CREATE INDEX IF NOT EXISTS events_reference ON events(reference);
CREATE TABLE IF NOT EXISTS lots (
    lot TEXT PRIMARY KEY, sku TEXT NOT NULL, created_event TEXT NOT NULL REFERENCES events(id)
);
CREATE TABLE IF NOT EXISTS stock (
    lot TEXT NOT NULL REFERENCES lots(lot), location TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity >= 0),
    PRIMARY KEY (lot, location)
);
CREATE TABLE IF NOT EXISTS movements (
    event_id TEXT NOT NULL REFERENCES events(id), line INTEGER NOT NULL, source TEXT NOT NULL,
    source_location TEXT NOT NULL, target TEXT NOT NULL, target_location TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    PRIMARY KEY (event_id, line)
);
CREATE INDEX IF NOT EXISTS movement_source ON movements(source);
CREATE INDEX IF NOT EXISTS movement_target ON movements(target);
CREATE TABLE IF NOT EXISTS edges (
    source TEXT NOT NULL REFERENCES lots(lot), target TEXT NOT NULL REFERENCES lots(lot),
    event_id TEXT NOT NULL REFERENCES events(id), PRIMARY KEY(source, target)
);
CREATE INDEX IF NOT EXISTS edges_target ON edges(target);
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY, root TEXT NOT NULL REFERENCES lots(lot), reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('open', 'closed')), opened TEXT NOT NULL,
    opened_by TEXT NOT NULL REFERENCES users(username), closed TEXT, closed_by TEXT REFERENCES users(username)
);
CREATE TABLE IF NOT EXISTS incident_lots (
    incident_id INTEGER NOT NULL REFERENCES incidents(id), lot TEXT NOT NULL REFERENCES lots(lot),
    PRIMARY KEY(incident_id, lot)
);
CREATE INDEX IF NOT EXISTS incident_lot_search ON incident_lots(lot, incident_id);
CREATE TABLE IF NOT EXISTS tasks (
    incident_id INTEGER NOT NULL REFERENCES incidents(id), event_id TEXT NOT NULL REFERENCES events(id),
    quantity INTEGER NOT NULL CHECK(quantity > 0), result TEXT, completed TEXT, actor TEXT REFERENCES users(username),
    PRIMARY KEY(incident_id, event_id)
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, incident_id INTEGER NOT NULL REFERENCES incidents(id), action TEXT NOT NULL,
    note TEXT NOT NULL, moment TEXT NOT NULL, actor TEXT NOT NULL REFERENCES users(username)
);
CREATE INDEX IF NOT EXISTS incident_audit ON audit(incident_id, id);
"""
DESCENDANTS = """
WITH RECURSIVE linked(lot) AS (
    SELECT lot FROM lots WHERE lot = ?
    UNION
    SELECT e.target FROM edges AS e JOIN linked AS l ON e.source = l.lot
)
"""
ANCESTORS = """
WITH RECURSIVE linked(lot) AS (
    SELECT lot FROM lots WHERE lot = ?
    UNION
    SELECT e.source FROM edges AS e JOIN linked AS l ON e.target = l.lot
)
"""
ACTIVE_HOLDS = """
SELECT COUNT(*) FROM incident_lots AS il JOIN incidents AS i ON i.id = il.incident_id
WHERE il.lot = s.lot AND i.status = 'open'
"""


def archive(db, incident, action, message, actor):
    db.execute("INSERT INTO audit (incident_id, action, note, moment, actor) VALUES (?, ?, ?, ?, ?)",
               (incident, action, message, now(), actor))


def open_incident_row(db, incident):
    row = db.execute("SELECT * FROM incidents WHERE id = ?", (incident,)).fetchone()
    if row is None:
        raise LookupError
    if row["status"] != "open":
        raise Conflict("Инцидент закрыт. Обновите страницу.")
    return row


class Store:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path, timeout=8)) as db, db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)

    @contextmanager
    def connect(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=8)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def account(self, username):
        with self.connect() as db:
            return db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

    def set_account(self, username, password, role):
        code(username, "Имя пользователя")
        if not 12 <= len(password) <= 128:
            raise RuleError("Пароль должен содержать от 12 до 128 символов.")
        if role not in ROLES:
            raise RuleError("Выберите допустимую роль.")
        encoded = generate_password_hash(password)
        with self.connect(write=True) as db:
            db.execute(
                """INSERT INTO users VALUES (?, ?, ?, 1) ON CONFLICT(username) DO UPDATE SET
                   password = excluded.password, role = excluded.role, revision = users.revision + 1""",
                (username, encoded, role),
            )

    def ingest(self, raw, actor):
        events = parse_events(raw)
        with self.connect(write=True) as db:
            return import_events(db, events, actor)

    def home(self, lot="", sku=""):
        with self.connect() as db:
            totals = db.execute(
                """SELECT (SELECT COUNT(*) FROM lots) AS lots,
                          (SELECT COUNT(*) FROM events) AS events,
                          (SELECT COUNT(*) FROM incidents WHERE status = 'open') AS open"""
            ).fetchone()
            rows = db.execute(
                f"""SELECT s.lot, l.sku, s.location, s.quantity, ({ACTIVE_HOLDS}) AS holds
                    FROM stock AS s JOIN lots AS l USING(lot)
                    WHERE s.quantity > 0 AND (? = '' OR s.lot = ?) AND (? = '' OR l.sku = ?)
                    ORDER BY s.lot, s.location LIMIT 101""", (lot, lot, sku, sku),
            ).fetchall()
            incidents = db.execute(
                "SELECT * FROM incidents ORDER BY status = 'open' DESC, id DESC LIMIT 25"
            ).fetchall()
            events = db.execute(
                "SELECT id, occurred, kind, reference, sku, actor FROM events ORDER BY occurred DESC, id DESC LIMIT 15"
            ).fetchall()
            return totals, rows[:100], len(rows) > 100, incidents, events

    def trace(self, lot, direction):
        expression = DESCENDANTS if direction == "forward" else ANCESTORS
        with self.connect() as db:
            lots = db.execute(
                expression + """SELECT l.*, ev.reference, ev.occurred, ev.kind FROM lots AS l
                                JOIN linked USING(lot) JOIN events AS ev ON ev.id = l.created_event
                                ORDER BY ev.occurred, l.lot""", (lot,),
            ).fetchall()
            edges = db.execute(
                expression + """SELECT e.source, e.target, e.event_id FROM edges AS e
                                JOIN linked AS src ON src.lot = e.source JOIN linked AS dst ON dst.lot = e.target
                                ORDER BY e.event_id, e.source, e.target""", (lot,),
            ).fetchall()
            warehouses = db.execute(
                expression + f"""SELECT s.*, ({ACTIVE_HOLDS}) AS holds FROM stock AS s JOIN linked USING(lot)
                                 WHERE s.quantity > 0 ORDER BY s.lot, s.location""", (lot,),
            ).fetchall()
            shipments = db.execute(
                expression + """SELECT e.id, e.reference, e.occurred, SUM(m.quantity) AS quantity
                                FROM movements AS m JOIN linked AS l ON l.lot = m.source
                                JOIN events AS e ON e.id = m.event_id WHERE e.kind = 'shipment'
                                GROUP BY e.id ORDER BY e.occurred, e.id""", (lot,),
            ).fetchall() if direction == "forward" else []
            root_holds = db.execute(
                """SELECT i.id FROM incident_lots AS il JOIN incidents AS i ON i.id = il.incident_id
                   WHERE il.lot = ? AND i.status = 'open' ORDER BY i.id""", (lot,),
            ).fetchall()
            return lots, edges, warehouses, shipments, root_holds

    def shipment_origins(self, reference):
        with self.connect() as db:
            return db.execute(
                """WITH RECURSIVE history(shipment, shipped_lot, prior_lot) AS (
                       SELECT e.id, m.source, m.source FROM events AS e JOIN movements AS m ON m.event_id = e.id
                       WHERE e.kind = 'shipment' AND (e.reference = ? OR e.id = ?)
                       UNION
                       SELECT h.shipment, h.shipped_lot, edge.source FROM history AS h JOIN edges AS edge ON edge.target = h.prior_lot
                   )
                   SELECT h.shipment, ev.reference, h.shipped_lot, h.prior_lot AS origin, pe.reference AS receipt
                   FROM history AS h JOIN events AS ev ON ev.id = h.shipment
                   JOIN lots AS l ON l.lot = h.prior_lot JOIN events AS pe ON pe.id = l.created_event
                   WHERE pe.kind = 'receipt' ORDER BY h.shipment, h.shipped_lot, h.prior_lot""", (reference, reference),
            ).fetchall()

    def open_incident(self, lot, reason, actor):
        reason = note(reason, "Основание карантина")
        with self.connect(write=True) as db:
            if not db.execute("SELECT 1 FROM lots WHERE lot = ?", (lot,)).fetchone():
                raise RuleError("Такая партия отсутствует.")
            cursor = db.execute(
                "INSERT INTO incidents (root, reason, status, opened, opened_by) VALUES (?, ?, 'open', ?, ?)",
                (lot, reason, now(), actor),
            )
            incident = cursor.lastrowid
            db.execute(DESCENDANTS + "INSERT INTO incident_lots SELECT ?, lot FROM linked", (lot, incident))
            db.execute(
                """INSERT INTO tasks (incident_id, event_id, quantity)
                   SELECT ?, e.id, SUM(m.quantity) FROM movements AS m JOIN events AS e ON e.id = m.event_id
                   JOIN incident_lots AS il ON il.lot = m.source AND il.incident_id = ?
                   WHERE e.kind = 'shipment' GROUP BY e.id""", (incident, incident),
            )
            archive(db, incident, "Открыт карантин", reason, actor)
            return incident

    def incident(self, incident):
        with self.connect() as db:
            case = db.execute("SELECT * FROM incidents WHERE id = ?", (incident,)).fetchone()
            if case is None:
                return None
            lots = db.execute(
                f"""SELECT l.lot, l.sku, s.location, s.quantity, ({ACTIVE_HOLDS.replace("s.lot", "l.lot")}) AS holds
                    FROM incident_lots AS il JOIN lots AS l USING(lot)
                    LEFT JOIN stock AS s ON s.lot = l.lot AND s.quantity > 0
                    WHERE il.incident_id = ? ORDER BY l.lot, s.location""", (incident,),
            ).fetchall()
            tasks = db.execute(
                """SELECT t.*, e.reference, e.occurred FROM tasks AS t JOIN events AS e ON e.id = t.event_id
                   WHERE t.incident_id = ? ORDER BY t.completed IS NOT NULL, e.occurred, e.id""", (incident,),
            ).fetchall()
            history = db.execute("SELECT * FROM audit WHERE incident_id = ? ORDER BY id DESC", (incident,)).fetchall()
            return case, lots, tasks, history

    def complete_task(self, incident, shipment, result, actor):
        result = note(result, "Результат проверки отгрузки")
        with self.connect(write=True) as db:
            open_incident_row(db, incident)
            cursor = db.execute(
                """UPDATE tasks SET result = ?, completed = ?, actor = ?
                   WHERE incident_id = ? AND event_id = ? AND completed IS NULL""",
                (result, now(), actor, incident, shipment),
            )
            if cursor.rowcount != 1:
                raise Conflict("Задача уже обработана или отсутствует.")
            archive(db, incident, f"Проверена отгрузка {shipment}", result, actor)

    def close_incident(self, incident, reason, actor):
        reason = note(reason, "Основание закрытия")
        with self.connect(write=True) as db:
            open_incident_row(db, incident)
            if db.execute(
                "SELECT 1 FROM tasks WHERE incident_id = ? AND completed IS NULL LIMIT 1", (incident,),
            ).fetchone():
                raise Conflict("Сначала отметьте результаты проверки всех отгрузок.")
            db.execute("UPDATE incidents SET status = 'closed', closed = ?, closed_by = ? WHERE id = ?",
                       (now(), actor, incident))
            archive(db, incident, "Инцидент закрыт", reason, actor)


    def movements(self, reference, kind, sku, page=None):
        clauses, values = [], []
        for value, condition in ((reference, "(e.reference = ? OR e.id = ?)"), (kind, "e.kind = ?"), (sku, "e.sku = ?")):
            if value:
                clauses.append(condition)
                values.extend([value] * condition.count("?"))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        limit = "" if page is None else " LIMIT 51 OFFSET ?"
        if limit:
            values.append((page - 1) * 50)
        with self.connect() as db:
            yield from db.execute(
                """SELECT e.id, e.occurred, e.kind, e.sku, e.reference, e.actor,
                          m.source, m.source_location, m.target, m.target_location, m.quantity
                   FROM movements AS m JOIN events AS e ON e.id = m.event_id"""
                + where + " ORDER BY e.occurred DESC, e.id DESC, m.line" + limit, values,
            )

    def backup(self, target):
        if target.resolve() == self.path.resolve():
            raise RuleError("Выберите другой файл для резервной копии.")
        try:
            with target.open("xb"):
                pass
        except FileExistsError as error:
            raise RuleError("Файл резервной копии уже существует. Выберите новый путь.") from error
        try:
            with closing(sqlite3.connect(self.path, timeout=8)) as db, closing(sqlite3.connect(target)) as copy:
                db.backup(copy)
        except (sqlite3.Error, OSError):
            target.unlink(missing_ok=True)
            raise
