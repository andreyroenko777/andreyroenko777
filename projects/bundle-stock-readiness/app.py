"""Локальное приложение для расчёта комплектации заказов."""
import argparse
from contextlib import closing
import csv
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import sqlite3

from flask import abort, Flask, redirect, render_template, request, Response, url_for
from werkzeug.serving import make_server

from planner import HEADERS, LABELS, MAX_INPUT, plan

ROOT = Path(__file__).resolve().parent
SUMMARY_FIELDS = ("part", "physical", "booked", "initial", "required", "allocated", "remaining", "missing")
SUMMARY_LABELS = ("Артикул", "Физический остаток", "Уже занято", "Свободно на входе", "Общий спрос",
                  "Выделено", "Свободно после расчёта", "Дефицит на весь спрос")
PAGE_SIZE = 15


def csv_response(filename, contents):
    return Response("\ufeff" + contents, mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
    })


def export_csv(report, kind):
    buffer = StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";")
    if kind == "components":
        writer.writerow(SUMMARY_LABELS)
        writer.writerows([row[key] for key in SUMMARY_FIELDS] for row in report["summary"])
    else:
        writer.writerow(("Заказ", "Набор", "Количество наборов", "Приоритет", "Зарегистрирован (UTC)",
                         "Статус", "Компонент", "Требуется", "Свободно на шаге", "Не хватает", "Выделено"))
        for order in report["orders"]:
            status = "Можно собрать" if order["ready"] else "Ожидает детали"
            for line in order["lines"]:
                writer.writerow((order["id"], order["bundle"], order["quantity"], order["priority"],
                                 order["registered"], status, line["part"], line["required"], line["free"],
                                 line["missing"], line["required"] if order["ready"] else 0))
    return csv_response(f"{kind}.csv", buffer.getvalue())


def create_app(directory):
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / "plans.sqlite3"
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=4_800_000, MAX_FORM_MEMORY_SIZE=4_800_000,
                      TRUSTED_HOSTS=["127.0.0.1", "localhost"])

    with closing(sqlite3.connect(file)) as connection, connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS plans (
            id INTEGER PRIMARY KEY, title TEXT NOT NULL, created TEXT NOT NULL, payload TEXT NOT NULL
        )""")

    def get_report(report_id):
        with closing(sqlite3.connect(file)) as connection:
            row = connection.execute(
                "SELECT title, created, payload FROM plans WHERE id = ?", (report_id,)
            ).fetchone()
        if row is None:
            abort(404)
        return row[0], row[1], json.loads(row[2])

    def form_page(sources=None, title="", error=None, status=200):
        with closing(sqlite3.connect(file)) as connection:
            history = connection.execute("SELECT id, title, created FROM plans ORDER BY id DESC LIMIT 20").fetchall()
        return render_template("index.html", history=history, labels=LABELS, headers=HEADERS,
                               sources=sources or {}, title=title, error=error,
                               limit=MAX_INPUT), status

    @app.after_request
    def response_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/")
    def index():
        return form_page()

    @app.post("/plans")
    def create_plan():
        origin = request.headers.get("Origin")
        if (origin and origin != request.host_url.rstrip("/")) or request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403)
        if request.form.get("mode") == "demo":
            title = "Демонстрация · Склад наборов"
            sources = {key: (ROOT / "demo" / f"{key}.csv").read_text(encoding="utf-8") for key in HEADERS}
        else:
            title = request.form.get("title", "").strip()
            sources = {key: request.form.get(key, "") for key in HEADERS}
        try:
            if not 1 <= len(title) <= 80:
                raise ValueError("Введите название расчёта длиной от 1 до 80 символов.")
            result = plan(sources)
        except ValueError as error:
            return form_page(sources, title, str(error), 422)
        try:
            with closing(sqlite3.connect(file)) as connection, connection:
                cursor = connection.execute(
                    "INSERT INTO plans (title, created, payload) VALUES (?, ?, ?)",
                    (title, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     json.dumps({"sources": sources, "result": result}, ensure_ascii=False)),
                )
                report_id = cursor.lastrowid
        except sqlite3.Error:
            app.logger.exception("Ошибка сохранения расчёта")
            return form_page(sources, title, "Не удалось сохранить расчёт. Проверьте доступ к папке данных и повторите.", 503)
        return redirect(url_for("show_plan", report_id=report_id), code=303)

    @app.get("/plans/<int:report_id>")
    def show_plan(report_id):
        title, created, payload = get_report(report_id)
        result = payload["result"]
        pages = (len(result["orders"]) + PAGE_SIZE - 1) // PAGE_SIZE
        page = request.args.get("page", 1, type=int)
        if not 1 <= page <= pages:
            abort(404)
        start = (page - 1) * PAGE_SIZE
        return render_template("plan.html", report_id=report_id, title=title, created=created,
                               result=result, orders=result["orders"][start:start + PAGE_SIZE],
                               page=page, pages=pages, labels=LABELS, fields=SUMMARY_FIELDS,
                               headings=SUMMARY_LABELS)

    @app.get("/plans/<int:report_id>/export/<kind>.csv")
    def download_export(report_id, kind):
        if kind not in {"orders", "components"}:
            abort(404)
        return export_csv(get_report(report_id)[2]["result"], kind)

    @app.get("/plans/<int:report_id>/sources/<kind>.csv")
    def download_source(report_id, kind):
        if kind not in HEADERS:
            abort(404)
        source = get_report(report_id)[2]["sources"][kind].removeprefix("\ufeff")
        return csv_response(f"source-{kind}.csv", source)

    @app.get("/templates/<kind>.csv")
    def download_template(kind):
        if kind not in HEADERS:
            abort(404)
        return csv_response(f"{kind}.csv", ",".join(HEADERS[kind]) + "\r\n")

    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def show_error(error):
        messages = {403: "Откройте приложение напрямую и повторите действие.",
                    404: "Этот расчёт или файл отсутствует.", 413: "Размер запроса превышен. Проверьте размер CSV."}
        return render_template("error.html", message=messages[error.code]), error.code

    return app


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Запустить локальный расчёт комплектации.")
    cli.add_argument("--port", type=int, default=5050, help="Порт приложения")
    cli.add_argument("--data-dir", type=Path, default=ROOT / "data", help="Папка истории")
    args = cli.parse_args()
    with make_server("127.0.0.1", args.port, create_app(args.data_dir), threaded=True) as server:
        print(f"Откройте http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
