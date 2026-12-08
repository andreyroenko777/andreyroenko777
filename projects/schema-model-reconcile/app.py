"""Локальный кабинет сверки модели данных."""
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

from compare import LABELS, compare

ROOT = Path(__file__).resolve().parent
LIMIT = 350_000


def create_app(directory):
    directory.mkdir(parents=True, exist_ok=True)
    database = directory / "reports.sqlite3"
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=4_000_000, MAX_FORM_MEMORY_SIZE=4_000_000,
                      TRUSTED_HOSTS=["127.0.0.1", "localhost"])

    def query(statement, values=()):
        with closing(sqlite3.connect(database)) as conn, conn:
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

    def render(report=None, inputs=None, error=None, status=200):
        history = query("SELECT id, title, created FROM reports ORDER BY id DESC LIMIT 50")
        level = request.args.get("level", "")
        search = request.args.get("q", "")[:120].strip()
        findings = []
        if report:
            for finding in report["result"]["findings"]:
                if (level in LABELS and finding["level"] != level):
                    continue
                if search.casefold() in " ".join(finding.values()).casefold():
                    findings.append(finding)
        return render_template("index.html", history=history, labels=LABELS, inputs=inputs or {},
                               error=error, report=report, findings=findings, level=level, search=search), status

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
        return render(error="Суммарный размер запроса превышает 4 МБ.", status=413)

    @app.get("/")
    def index():
        inputs = {}
        if request.args.get("example") == "1":
            inputs = {"title": "Учебный кружок · пример",
                      "model": (ROOT / "examples/model.json").read_text(encoding="utf-8"),
                      "sql": (ROOT / "examples/schema.sql").read_text(encoding="utf-8")}
        return render(inputs=inputs)

    @app.post("/reports")
    def create_report():
        origin = request.headers.get("Origin")
        if (origin and origin != request.host_url.rstrip("/")) or request.headers.get("Sec-Fetch-Site") == "cross-site":
            return render(error="Откройте локальную страницу и повторите сверку из формы.", status=403)
        values = {name: request.form.get(name, "").strip().lstrip("\ufeff")
                  for name in ("title", "model", "sql")}
        if not 1 <= len(values["title"]) <= 120 or not values["model"] or not values["sql"]:
            return render(inputs=values, error="Укажите название и добавьте оба описания.", status=422)
        if any(len(values[key].encode("utf-8")) > LIMIT for key in ("model", "sql")):
            return render(inputs=values, error="Каждое описание должно быть меньше или равно 350 КБ.", status=422)
        try:
            result = compare(values["model"], values["sql"])
        except (ValueError, RecursionError) as error:
            message = str(error) if isinstance(error, ValueError) else "Вложенность документа слишком велика."
            return render(inputs=values, error=message, status=422)
        saved = query("INSERT INTO reports (title, created, result) VALUES (?, ?, ?) RETURNING id",
                      (values["title"], datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       json.dumps(result, ensure_ascii=False)))[0]
        return redirect(url_for("view_report", identifier=saved["id"], _anchor="report"), code=303)

    @app.get("/reports/<int:identifier>")
    def view_report(identifier):
        report = get_report(identifier)
        return render(report=report) if report else render(error="Отчёт не найден.", status=404)

    @app.get("/reports/<int:identifier>/export")
    def download(identifier):
        report = get_report(identifier)
        if not report:
            return render(error="Отчёт не найден.", status=404)
        return Response(make_csv(report["result"]), content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=schema-reconciliation.csv"})

    return app


def make_csv(result):
    def safe(value):
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value

    stream = StringIO(newline="")
    writer = csv.writer(stream, delimiter=";")
    writer.writerow(["Статус", "Объект", "Правило", "По модели", "В SQL", "Проверка"])
    writer.writerow([result["verdict"], "", "", "", "", ""])
    for item in result["findings"]:
        row = [LABELS[item["level"]], *(item[k] for k in ("location", "rule", "expected", "actual", "check"))]
        writer.writerow(map(safe, row))
    return "\ufeff" + stream.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Сверка модели данных со схемой PostgreSQL")
    parser.add_argument("--port", type=int, default=8733, help="Порт локального приложения")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "instance", help="Папка истории")
    options = parser.parse_args()
    with make_server("127.0.0.1", options.port, create_app(options.data_dir), threaded=True) as server:
        print(f"Откройте http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
