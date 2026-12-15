"""Локальная проверка распределения обращений."""
import argparse
from contextlib import closing
import csv
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import sqlite3

from flask import Flask, Response, redirect, render_template, request, url_for
from werkzeug.serving import make_server

from inputs import TICKET_HEADER
from routing import simulate

ROOT = Path(__file__).resolve().parent
FORM_FIELDS = ("title", "tickets", "config")


def create_app(directory):
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / "reports.sqlite3"
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=1_900_000, MAX_FORM_MEMORY_SIZE=1_900_000,
                      TRUSTED_HOSTS=["127.0.0.1", "localhost"])

    def query(statement, values=()):
        with closing(sqlite3.connect(file)) as conn, conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(statement, values).fetchall()]

    query("""CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY, title TEXT NOT NULL, created TEXT NOT NULL, result TEXT NOT NULL
    )""")

    def get_report(identifier):
        rows = query("SELECT * FROM reports WHERE id = ?", (identifier,))
        if not rows:
            return None
        row = rows[0]
        row["result"] = json.loads(row["result"])
        return row

    def page(report=None, inputs=None, error=None, status=200):
        history = query("SELECT id, title, created FROM reports ORDER BY id DESC LIMIT 50")
        return render_template("index.html", history=history, report=report, inputs=inputs or {},
                               error=error), status

    @app.after_request
    def headers(response):
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        })
        return response

    @app.errorhandler(413)
    def too_large(_):
        return page(error="Уменьшите объём запроса. Каждый файл должен занимать до 225 КБ.", status=413)

    @app.get("/")
    def index():
        if request.args.get("example") == "1":
            example = {"title": "Служба поддержки · пример"}
            example["tickets"] = (ROOT / "examples" / "tickets.csv").read_text(encoding="utf-8")
            example["config"] = (ROOT / "examples" / "config.json").read_text(encoding="utf-8")
            return page(inputs=example)
        return page()

    @app.get("/templates/tickets.csv")
    def ticket_template():
        return Response(",".join(TICKET_HEADER) + "\n", content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=tickets-template.csv"})

    @app.get("/templates/config.json")
    def config_template():
        return Response((ROOT / "examples" / "config.json").read_text(encoding="utf-8"),
                        content_type="application/json; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=config-template.json"})

    @app.post("/reports")
    def create():
        origin = request.headers.get("Origin")
        if (origin and origin != request.host_url.rstrip("/")) or request.headers.get("Sec-Fetch-Site") == "cross-site":
            return page(error="Откройте локальную страницу и повторите расчёт из формы.", status=403)
        values = {key: request.form.get(key, "").strip() for key in FORM_FIELDS}
        if not 1 <= len(values["title"]) <= 100:
            return page(inputs=values, error="Укажите название до 100 символов.", status=422)
        try:
            result = simulate(values["config"], values["tickets"])
        except ValueError as error:
            return page(inputs=values, error=str(error), status=422)
        row = query("INSERT INTO reports (title, created, result) VALUES (?, ?, ?) RETURNING id",
                    (values["title"], datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     json.dumps(result, ensure_ascii=False)))[0]
        return redirect(url_for("view", identifier=row["id"], _anchor="report"), code=303)

    @app.get("/reports/<int:identifier>")
    def view(identifier):
        report = get_report(identifier)
        if not report:
            return page(error="Протокол не найден.", status=404)
        return page(report=report)

    @app.get("/reports/<int:identifier>/export")
    def export(identifier):
        report = get_report(identifier)
        if not report:
            return page(error="Протокол не найден.", status=404)
        return Response(to_csv(report["result"]), content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=support-routing.csv"})

    return app


def to_csv(result):
    fields = ("id", "received", "channel", "topic", "urgency", "selected", "preferred",
              "reserve", "assigned", "status", "due_local", "due_utc", "explanation")
    labels = ("ID", "Поступило UTC", "Канал", "Тема", "Срочность", "Выбранное правило",
              "Основная очередь", "Резервная очередь", "Назначено", "Результат",
              "Срок по календарю", "Срок UTC", "Причина", "Подходящие правила")
    stream = StringIO(newline="")
    writer = csv.writer(stream, delimiter=";")
    writer.writerow(labels)
    for row in result["rows"]:
        values = [row[field] for field in fields] + [", ".join(row["matched"])]
        writer.writerow("'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value
                        for value in values)
    return "\ufeff" + stream.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Проверка маршрутизации обращений в службу поддержки")
    parser.add_argument("--port", type=int, default=8738, help="Порт локального приложения")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "instance", help="Папка истории")
    options = parser.parse_args()
    with make_server("127.0.0.1", options.port, create_app(options.data_dir), threaded=True) as server:
        print(f"Откройте http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
