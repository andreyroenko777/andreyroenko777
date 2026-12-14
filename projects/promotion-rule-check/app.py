"""Локальная проверка правил акций."""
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

from pricing import HEADER, quote, read_cart, read_rules, scan

ROOT = Path(__file__).resolve().parent
FORM_FIELDS = ("title", "day", "channel", "segment", "subtotal", "rules")


def create_app(directory):
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / "reports.sqlite3"
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=300_000, MAX_FORM_MEMORY_SIZE=300_000,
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
        return page(error="Уменьшите объём запроса. Таблица правил должна занимать до 60 КБ.", status=413)

    @app.get("/")
    def index():
        if request.args.get("example") == "1":
            example = (ROOT / "examples" / "rules.csv").read_text(encoding="utf-8")
            return page(inputs=dict(title="Декабрьские акции · пример", day="2026-12-14",
                                    channel="сайт", segment="постоянный", subtotal="2000.00", rules=example))
        return page()

    @app.get("/template.csv")
    def blank():
        return Response(",".join(HEADER) + "\n", content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=promotion-template.csv"})

    @app.post("/reports")
    def create():
        origin = request.headers.get("Origin")
        if (origin and origin != request.host_url.rstrip("/")) or request.headers.get("Sec-Fetch-Site") == "cross-site":
            return page(error="Откройте локальную страницу и повторите расчёт из формы.", status=403)
        values = {key: request.form.get(key, "").strip() for key in FORM_FIELDS}
        if not 1 <= len(values["title"]) <= 100:
            return page(inputs=values, error="Укажите название до 100 символов.", status=422)
        try:
            rules = read_rules(values["rules"])
            result = {"quote": quote(rules, read_cart(values)), "overlaps": scan(rules), "inputs": values}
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
        inputs = report["result"]["inputs"]
        case = request.args.get("case", type=int)
        if case is not None:
            overlaps = report["result"]["overlaps"]
            if not 0 <= case < len(overlaps):
                return page(report=report, inputs=inputs, error="Корзина для проверки не найдена.", status=404)
            inputs = {**inputs, **overlaps[case]["witness"]}
        return page(report=report, inputs=inputs)

    @app.get("/reports/<int:identifier>/export")
    def export(identifier):
        report = get_report(identifier)
        if not report:
            return page(error="Протокол не найден.", status=404)
        return Response(to_csv(report["result"]), content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=promotion-review.csv"})

    return app


def to_csv(result):
    fields = ("day", "channel", "segment", "subtotal")
    stream = StringIO(newline="")
    writer = csv.writer(stream, delimiter=";")

    def row(*values):
        writer.writerow("'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@"))
                        else value for value in values)

    cart, calculation = result["inputs"], result["quote"]
    row("Раздел", "Дата", "Канал", "Сегмент", "Сумма корзины", "Скидка", "К оплате",
        "Правило", "Связанное правило", "Приоритет", "Решение", "Условия")
    row("Корзина", *(cart[key] for key in fields), calculation["discount"], calculation["total"],
        calculation["selected"], "", "", "Конфликт приоритета" if calculation["conflict"] else "Расчёт завершён", "")
    for decision in calculation["decisions"]:
        row("Правило", *(cart[key] for key in fields), "", "", decision["id"], "",
            decision["priority"], decision["decision"], ", ".join(decision["failures"]))
    for finding in result["overlaps"]:
        row("Пересечение", *(finding["witness"][key] for key in fields), "", "", finding["first"], finding["second"],
            "", "Конфликт приоритета" if finding["conflict"] else "Есть пересечение", "")
    return "\ufeff" + stream.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Проверка акций интернет-магазина")
    parser.add_argument("--port", type=int, default=8737, help="Порт локального приложения")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "instance", help="Папка истории")
    options = parser.parse_args()
    with make_server("127.0.0.1", options.port, create_app(options.data_dir), threaded=True) as server:
        print(f"Откройте http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
