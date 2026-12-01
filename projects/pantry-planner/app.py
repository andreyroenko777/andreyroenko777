"""Запуск приложения для меню и покупок на компьютере."""

from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import argparse
import json
import re
import sqlite3
import webbrowser

from pantry import (Conflict, Invalid, add_lot, add_meal, cancel, cook, database,
                    discard, initialize, reschedule, seed, view)


STATIC = Path(__file__).with_name("static")
MEAL_ACTION = re.compile(r"/api/meals/([1-9][0-9]{0,15})/(cook|schedule|cancel)")
LOT_ACTION = re.compile(r"/api/lots/([1-9][0-9]{0,15})/discard")


class Handler(BaseHTTPRequestHandler):
    assets = {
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

    def json(self, status, payload):
        self.send_bytes(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")

    def get_path(self):
        return self.path.split("?", 1)[0]

    def authorized(self, mutation=False):
        host = f"127.0.0.1:{self.server.server_port}"
        origin = self.headers.get("Origin")
        if self.headers.get("Host") != host or (mutation and origin not in (None, f"http://{host}")):
            self.json(HTTPStatus.FORBIDDEN, {"error": "Откройте локальный адрес приложения."})
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        path = self.get_path()
        try:
            if path in self.assets:
                name, media = self.assets[path]
                self.send_bytes(HTTPStatus.OK, (STATIC / name).read_bytes(), media)
            elif path == "/api/state":
                with database(self.server.db) as connection:
                    state = view(connection, date.today().isoformat())
                self.json(HTTPStatus.OK, {"state": state})
            else:
                self.json(HTTPStatus.NOT_FOUND, {"error": "Страница не найдена."})
        except (OSError, sqlite3.Error):
            self.json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Не удалось открыть приложение или базу."})

    def do_POST(self):
        if not self.authorized(mutation=True):
            return
        try:
            body = self.read_json()
            today = date.today().isoformat()
            with database(self.server.db, write=True) as connection:
                message = self.action(connection, self.get_path(), body, today)
                state = view(connection, today)
            self.json(HTTPStatus.OK, {"message": message, "state": state})
        except Invalid as error:
            self.json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except Conflict as error:
            self.json(HTTPStatus.CONFLICT, {"error": str(error)})
        except sqlite3.Error:
            self.json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Не удалось сохранить данные."})

    def read_json(self):
        media = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        size = self.headers.get("Content-Length", "")
        if media != "application/json" or not size.isascii() or not size.isdecimal() or len(size) > 5:
            raise Invalid("Ожидается JSON-запрос.")
        if not 0 < int(size) <= 30000:
            raise Invalid("Размер запроса выходит за пределы.")
        try:
            result = json.loads(self.rfile.read(int(size)).decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError) as error:
            raise Invalid("Запрос содержит неверные данные.") from error
        if not isinstance(result, dict):
            raise Invalid("Ожидается объект.")
        return result

    @staticmethod
    def action(connection, path, body, today):
        if path == "/api/lots":
            lot = add_lot(connection, body)
            return "Запас добавлен." if lot is not None else "Продукт добавлен в список ингредиентов."
        if path == "/api/meals":
            add_meal(connection, body, today)
            return "Блюдо добавлено в меню."
        if path == "/api/demo":
            seed(connection, today)
            return "Вымышленный пример загружен."
        if lot := LOT_ACTION.fullmatch(path):
            discard(connection, int(lot[1]))
            return "Остаток убран из запасов."
        if meal := MEAL_ACTION.fullmatch(path):
            record, operation = int(meal[1]), meal[2]
            if operation == "cook":
                applied = cook(connection, record, today)
                return "Приготовление отмечено. Запасы обновлены." if applied else "Блюдо уже отмечено."
            if operation == "schedule":
                reschedule(connection, record, body.get("day"), today)
                return "Дата приготовления изменена."
            cancel(connection, record)
            return "Блюдо удалено из плана."
        raise Invalid("Действие не найдено.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path.home() / ".pantry-planner" / "data.sqlite3")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        initialize(args.db)
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except (OSError, OverflowError, sqlite3.Error) as error:
        parser.exit(2, f"Ошибка запуска: {error}\n")
    server.db = args.db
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
