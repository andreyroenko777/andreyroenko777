"""Локальное приложение для сравнения полной стоимости покупок."""

from contextlib import closing
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import argparse
import json
import re
import sqlite3
import webbrowser


STATIC = Path(__file__).with_name("static")
MONTH_LIMIT = 120
MAX_OPTIONS = 8
MONEY = re.compile(r"[0-9]{1,10}(?:[.,][0-9]{1,2})?")
ROUTE = re.compile(r"/api/comparisons/([1-9][0-9]{0,15})")


class InputError(ValueError):
    pass


class Conflict(ValueError):
    pass


def short_text(value, maximum, label, required=False):
    if not isinstance(value, str):
        raise InputError(f"{label}: введите текст.")
    value = value.strip()
    if len(value) > maximum or (required and not value):
        raise InputError(f"{label}: допустимо от {int(required)} до {maximum} символов.")
    return value


def money(value, label):
    if not isinstance(value, str) or not MONEY.fullmatch(value.strip()):
        raise InputError(f"{label}: укажите сумму от 0 до 9 999 999 999,99.")
    return format(Decimal(value.strip().replace(",", ".")), ".2f")


def count(value, label, minimum=1, maximum=MONTH_LIMIT):
    if type(value) is int and minimum <= value <= maximum:
        return value
    raise InputError(f"{label}: укажите целое число от {minimum} до {maximum}.")


def source_url(value):
    url = short_text(value, 2048, "Ссылка")
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username
                and not parsed.password and not any(ch.isspace() or ch in "\\<>" for ch in url)):
            return url
    except ValueError:
        pass
    raise InputError("Ссылка должна начинаться с http:// или https:// и содержать адрес сайта.")


def validate(payload):
    if not isinstance(payload, dict):
        raise InputError("Ожидается объект сравнения.")
    options = payload.get("options")
    if not isinstance(options, list) or not 1 <= len(options) <= MAX_OPTIONS:
        raise InputError(f"Добавьте от 1 до {MAX_OPTIONS} вариантов.")
    normalized = []
    for number, option in enumerate(options, 1):
        if not isinstance(option, dict):
            raise InputError(f"Вариант {number}: проверьте поля.")
        prefix = f"Вариант {number}"
        normalized.append({
            "name": short_text(option.get("name"), 80, f"{prefix}, название", required=True),
            "price": money(option.get("price"), f"{prefix}, цена"),
            "delivery": money(option.get("delivery"), f"{prefix}, доставка"),
            "recurring": money(option.get("recurring"), f"{prefix}, регулярный расход"),
            "every": count(option.get("every"), f"{prefix}, интервал расхода"),
            "url": source_url(option.get("url", "")),
        })
    return {
        "title": short_text(payload.get("title"), 100, "Название сравнения", required=True),
        "months": count(payload.get("months"), "Срок"),
        "options": normalized,
    }


def calculate(comparison):
    months = comparison["months"]
    results = []
    for option in comparison["options"]:
        purchase = Decimal(option["price"]) + Decimal(option["delivery"])
        recurring = Decimal(option["recurring"])
        period = option["every"]
        points = [purchase + recurring * (month // period) for month in range(MONTH_LIMIT + 1)]
        results.append({
            "purchase": purchase,
            "recurring": recurring * (months // period),
            "payments": months // period if recurring else 0,
            "total": points[months],
            "points": points,
        })

    def leaders_at(month):
        totals = [item["points"][month] for item in results]
        best = min(totals)
        return [index for index, total in enumerate(totals) if total == best]

    initial = leaders_at(0)
    switch = None
    if len(results) > 1:
        for month in range(1, MONTH_LIMIT + 1):
            leaders = leaders_at(month)
            if leaders != initial:
                switch = {"month": month, "before": initial, "after": leaders}
                break

    for item in results:
        item["points"] = [format(value, ".2f") for value in item["points"][:months + 1]]
        for name in ("purchase", "recurring", "total"):
            item[name] = format(item[name], ".2f")
    return {"options": results, "leaders": leaders_at_horizon(results), "switch": switch}


def leaders_at_horizon(results):
    totals = [Decimal(item["total"]) for item in results]
    lowest = min(totals)
    return [index for index, total in enumerate(totals) if total == lowest]


def connect(path):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def prepare(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS comparisons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                payload TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
        """)


def save(path, comparison, record=None, revision=None):
    serialized = json.dumps(comparison, ensure_ascii=False)
    with closing(connect(path)) as connection, connection:
        if record is None:
            cursor = connection.execute("INSERT INTO comparisons (title, payload) VALUES (?, ?)",
                                        (comparison["title"], serialized))
            return cursor.lastrowid, 1
        cursor = connection.execute("""
            UPDATE comparisons SET title = ?, payload = ?, revision = revision + 1,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ? AND revision = ?
            """, (comparison["title"], serialized, record, revision))
        if not cursor.rowcount:
            raise Conflict("Сравнение изменилось в другой вкладке. Откройте сохранённую версию.")
        return record, revision + 1


def demo():
    return {
        "title": "Два принтера",
        "months": 12,
        "options": [
            {"name": "Принтер А", "price": "8500", "delivery": "500",
             "recurring": "2600", "every": 3, "url": ""},
            {"name": "Принтер Б", "price": "14000", "delivery": "0",
             "recurring": "1250", "every": 4, "url": ""},
        ],
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "PurchaseCompare"
    routes = {
        "/": ("index.html", "text/html; charset=utf-8"),
        "/style.css": ("style.css", "text/css; charset=utf-8"),
        "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    }

    def send_bytes(self, status, payload, media):
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(payload)

    def reply(self, status, value):
        self.send_bytes(status, json.dumps(value, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def dispatch(self, method):
        try:
            self.handle_route(method)
        except InputError as error:
            self.reply(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except Conflict as error:
            self.reply(HTTPStatus.CONFLICT, {"error": str(error)})
        except sqlite3.Error:
            self.reply(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Не удалось открыть или записать базу."})

    def handle_route(self, method):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host:
            self.reply(HTTPStatus.FORBIDDEN, {"error": "Используйте локальный адрес приложения."})
            return
        path = self.path.split("?", 1)[0]
        record = ROUTE.fullmatch(path)
        if method == "GET":
            self.get(path, int(record[1]) if record else None)
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{host}":
            self.reply(HTTPStatus.FORBIDDEN, {"error": "Недопустимый источник запроса."})
            return
        if method == "POST" and path == "/api/calculate":
            self.reply(HTTPStatus.OK, calculate(validate(self.read_payload())))
        elif method == "POST" and path == "/api/comparisons":
            self.save_response()
        elif method == "PUT" and record:
            self.save_response(int(record[1]))
        elif method == "DELETE" and record:
            self.remove(int(record[1]))
        else:
            self.missing()

    def get(self, path, record):
        if path in self.routes:
            name, media = self.routes[path]
            self.send_bytes(HTTPStatus.OK, STATIC.joinpath(name).read_bytes(), media)
        elif path == "/api/demo":
            self.reply(HTTPStatus.OK, demo())
        elif path == "/api/comparisons":
            with closing(connect(self.server.database)) as connection:
                rows = connection.execute(
                    "SELECT id, title FROM comparisons ORDER BY updated_at DESC, id DESC"
                ).fetchall()
            self.reply(HTTPStatus.OK, [dict(row) for row in rows])
        elif record is not None:
            with closing(connect(self.server.database)) as connection:
                row = connection.execute("SELECT payload, revision FROM comparisons WHERE id = ?",
                                         (record,)).fetchone()
            if row is None:
                self.missing()
                return
            self.reply(HTTPStatus.OK, {"id": record, "revision": row["revision"],
                                       "comparison": json.loads(row["payload"])})
        else:
            self.missing()

    def read_payload(self):
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        length = self.headers.get("Content-Length", "")
        if content_type != "application/json" or not length.isascii() or not length.isdecimal() or len(length) > 5:
            raise InputError("Ожидается JSON-запрос.")
        if not 0 < int(length) <= 50000:
            raise InputError("Размер запроса выходит за пределы.")
        try:
            data = json.loads(self.rfile.read(int(length)).decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError) as error:
            raise InputError("Запрос содержит повреждённые данные.") from error
        if not isinstance(data, dict):
            raise InputError("Ожидается объект.")
        return data

    def save_response(self, record=None):
        payload = self.read_payload()
        comparison = validate(payload)
        revision = count(payload.get("revision"), "Версия", maximum=2**53 - 2) if record else None
        identity, new_revision = save(self.server.database, comparison, record, revision)
        self.reply(HTTPStatus.OK, {"id": identity, "revision": new_revision,
                                   "comparison": comparison, "result": calculate(comparison)})

    def remove(self, record):
        revision = count(self.read_payload().get("revision"), "Версия", maximum=2**53 - 2)
        with closing(connect(self.server.database)) as connection, connection:
            cursor = connection.execute("DELETE FROM comparisons WHERE id = ? AND revision = ?",
                                        (record, revision))
            if not cursor.rowcount:
                raise Conflict("Сравнение уже изменилось или удалено.")
        self.reply(HTTPStatus.OK, {"deleted": record})

    def missing(self):
        self.reply(HTTPStatus.NOT_FOUND, {"error": "Страница или сравнение не найдены."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path.home() / ".purchase-compare" / "data.sqlite3")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        prepare(args.db)
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except (OSError, sqlite3.Error, OverflowError) as error:
        parser.exit(2, f"Ошибка запуска: {error}\n")
    server.database = args.db
    address = f"http://127.0.0.1:{server.server_port}"
    print(address, flush=True)
    if not args.no_browser:
        webbrowser.open(address)
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
