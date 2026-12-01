"""Локальный интерфейс аналитических проектов портфолио."""

import argparse
import json
import sqlite3
import sys
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_REQUEST = 3_000_000


def serve(config, analyze, demo, project_dir):
    parser = argparse.ArgumentParser(description=config["title"])
    parser.add_argument("--port", type=int, default=config["port"])
    parser.add_argument("--data-dir", type=Path, default=project_dir / ".local")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    database = args.data_dir / "reports.sqlite3"

    def query(sql, values=()):
        with sqlite3.connect(database) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(sql, values).fetchall()]

    query("""CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT NOT NULL,
        name TEXT NOT NULL, result TEXT NOT NULL
    )""")

    class Handler(BaseHTTPRequestHandler):
        def send_bytes(self, status, content, media):
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(content)

        def send_json(self, status, data):
            self.send_bytes(status, json.dumps(data, ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8")

        def allowed(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") == host and self.headers.get("Origin", f"http://{host}") == f"http://{host}":
                return True
            self.send_json(403, {"error": "Откройте приложение по локальному адресу из терминала."})
            return False

        def do_GET(self):
            if not self.allowed():
                return
            path = urlsplit(self.path).path
            if path in ASSETS:
                file, media = ASSETS[path]
                self.send_bytes(200, Path(__file__).with_name(file).read_bytes(), media)
            elif path == "/api/config":
                self.send_json(200, config)
            elif path == "/api/demo":
                self.send_json(200, demo())
            elif path == "/api/history":
                self.send_json(200, query("SELECT id, name, created FROM reports ORDER BY id DESC LIMIT 50"))
            elif path.startswith("/api/history/") and path.removeprefix("/api/history/").isdigit():
                identifier = path.removeprefix("/api/history/")
                rows = query("SELECT result FROM reports WHERE id = ?", (identifier,))
                self.send_json(200, json.loads(rows[0]["result"])) if rows else self.send_json(404, {"error": "Отчёт не найден."})
            else:
                self.send_json(404, {"error": "Страница не найдена."})

        def do_POST(self):
            if not self.allowed():
                return
            if urlsplit(self.path).path != "/api/analyze":
                self.send_json(404, {"error": "Страница не найдена."})
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json(415, {"error": "Ожидаются данные в формате JSON."})
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                length = 0
            if not 0 < length <= MAX_REQUEST:
                self.send_json(413, {"error": "Общий размер данных должен быть меньше 3 МБ."})
                return
            try:
                data = json.loads(self.rfile.read(length))
                fields = {field["id"]: field for field in config["fields"]}
                if not isinstance(data, dict) or set(data) - (fields.keys() | {"name"}):
                    raise ValueError("Проверьте поля формы.")
                for field_id, field in fields.items():
                    value = data.get(field_id, "")
                    if not isinstance(value, str) or (field.get("required", True) and not value.strip()):
                        raise ValueError(f"Заполните поле «{field['label']}».")
                    data[field_id] = value
                result = analyze(data)
                name = data.get("name", "")
                if not isinstance(name, str) or len(name) > 160:
                    raise ValueError("Название отчёта должно содержать до 160 символов.")
                result["name"] = name.strip() or config["title"]
                result["created"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                serialized = json.dumps(result, ensure_ascii=False, allow_nan=False)
            except ValueError as error:
                self.send_json(422, {"error": str(error)})
                return
            except Exception:
                import traceback
                traceback.print_exc()
                self.send_json(500, {"error": "Не удалось сформировать отчёт. Подробности есть в терминале."})
                return
            try:
                query("INSERT INTO reports (created, name, result) VALUES (?, ?, ?)",
                      (result["created"], result["name"], serialized))
            except sqlite3.Error:
                self.send_json(503, {"error": "Не удалось сохранить отчёт. Проверьте доступ к локальной базе."})
                return
            self.send_json(200, result)

        def do_DELETE(self):
            if not self.allowed():
                return
            path = urlsplit(self.path).path
            identifier = path.removeprefix("/api/history/")
            if not path.startswith("/api/history/") or not identifier.isdigit():
                self.send_json(404, {"error": "Отчёт не найден."})
                return
            query("DELETE FROM reports WHERE id = ?", (identifier,))
            self.send_json(200, {"ok": True})

    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        print(url, flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def launch(project_dir, config, analyze, demo):
    try:
        serve(config, analyze, demo, project_dir)
    except OSError as error:
        sys.exit(f"Не удалось запустить приложение. {error}")
