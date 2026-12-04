"""Хранилище загрузок и SQL-запросы витрины."""

import csv
import json
from contextlib import contextmanager
from datetime import datetime
from io import StringIO
from pathlib import Path
from threading import Lock
from uuid import uuid4

import duckdb

from journal import COLUMNS, utc_now

SQL = Path(__file__).with_name("sql")
SCOPE = """
WITH filtered AS (
    SELECT * FROM episodes
    WHERE import_id = ?
      AND (? IS NULL OR stage = ?)
      AND (CAST(? AS DATE) IS NULL OR CAST(entered_at AS DATE) >= ?)
      AND (CAST(? AS DATE) IS NULL OR CAST(entered_at AS DATE) <= ?)
)
"""
DETAIL = """
SELECT request_id, revision, stage, entered_at, exited_at, deadline,
       hours, breached, exit_decision
FROM filtered ORDER BY entered_at DESC, request_id, revision
"""
EPISODE_COLUMNS = ("request_id", "revision", "stage", "entered_at", "exited_at",
                   "deadline", "hours", "breached", "exit_decision")


def json_value(value):
    return value.isoformat(timespec="microseconds") + "Z" if isinstance(value, datetime) else value


def mapped(cursor):
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, map(json_value, row))) for row in cursor.fetchall()]


class Warehouse:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self.lock = Lock()
        self.metrics = (SQL / "metrics.sql").read_text(encoding="utf-8")
        with self.database() as db:
            for file in ("schema.sql", "episodes.sql"):
                db.execute((SQL / file).read_text(encoding="utf-8"))

    @contextmanager
    def database(self):
        with self.lock:
            with duckdb.connect(self.path, config={"threads": "2", "enable_external_access": "false"}) as db:
                yield db

    def add(self, name, as_of, events, quality):
        identifier = uuid4()
        with self.database() as db:
            db.begin()
            try:
                db.execute("INSERT INTO imports VALUES (?, ?, ?, ?, ?)",
                           [identifier, name, utc_now(), as_of, json.dumps(quality, ensure_ascii=False)])
                if events:
                    db.executemany("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                   [(identifier, *event.values()) for event in events])
                db.commit()
            except Exception:
                db.rollback()
                raise
        return identifier

    def imports(self):
        with self.database() as db:
            return mapped(db.execute("SELECT id, name, created, as_of FROM imports ORDER BY created DESC LIMIT 50"))

    def report(self, identifier, stage, start, end, page):
        params = [identifier, stage, stage, start, start, end, end]
        with self.database() as db:
            records = mapped(db.execute("SELECT * FROM imports WHERE id = ?", [identifier]))
            if not records:
                return None
            record = records[0]
            record["quality"] = json.loads(record["quality"])
            metrics = mapped(db.execute(SCOPE + self.metrics, params))
            rows = mapped(db.execute(SCOPE + DETAIL + " LIMIT 50 OFFSET ?", [*params, (page - 1) * 50]))
        return {"import": record, "total": metrics[0], "stages": metrics[1:], "rows": rows}

    def timeline(self, identifier, request_id):
        with self.database() as db:
            return mapped(db.execute(
                "SELECT " + ", ".join(COLUMNS) +
                " FROM events WHERE import_id = ? AND request_id = ? ORDER BY revision",
                [identifier, request_id],
            ))

    def export(self, identifier, stage, start, end):
        params = [identifier, stage, stage, start, start, end, end]
        with self.database() as db:
            if not db.execute("SELECT 1 FROM imports WHERE id = ?", [identifier]).fetchone():
                return None
            rows = db.execute(SCOPE + DETAIL, params).fetchall()
        dest = StringIO(newline="")
        writer = csv.writer(dest)
        writer.writerow(EPISODE_COLUMNS)
        writer.writerows(map(json_value, row) for row in rows)
        return dest.getvalue()
