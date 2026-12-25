"""Рабочее место администратора для проверки кадровых выгрузок."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import csv
from datetime import date, datetime, timezone
from io import StringIO
import json
from pathlib import Path
import sqlite3

from flask import abort, Flask, redirect, render_template, request, Response, url_for
from werkzeug.serving import make_server

from review import HEADERS, LABELS, STATUSES, Invalid, reconcile

ROOT = Path(__file__).resolve().parent
DECISIONS = {"confirm": "Согласовано", "decline": "Отклонено", "check": "На уточнение"}
PAGE_SIZE = 25


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def download(name, data):
    return Response("\ufeff" + data, mimetype="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def create_app(directory):
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / "reviews.sqlite3"
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=10_000_000, MAX_FORM_MEMORY_SIZE=10_000_000,
                      TRUSTED_HOSTS=["127.0.0.1", "localhost"])
    app.jinja_env.globals.update(statuses=STATUSES, decisions=DECISIONS)

    @contextmanager
    def connect(write=False):
        with closing(sqlite3.connect(file, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    with connect(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY, title TEXT NOT NULL, day TEXT NOT NULL, saved TEXT NOT NULL, payload TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS decisions (
            id INTEGER PRIMARY KEY, review_id INTEGER NOT NULL REFERENCES reviews(id), finding INTEGER NOT NULL,
            decision TEXT NOT NULL, comment TEXT NOT NULL, moment TEXT NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS events_by_finding ON decisions(review_id, finding, id)")

    @app.before_request
    def check_origin():
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if (origin and origin != request.host_url.rstrip("/")) or request.headers.get("Sec-Fetch-Site") == "cross-site":
                abort(403)

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def get_snapshot(db, number):
        row = db.execute("SELECT * FROM reviews WHERE id = ?", (number,)).fetchone()
        if row is None:
            abort(404)
        return row, json.loads(row["payload"])

    def report(number):
        with connect() as db:
            snapshot, data = get_snapshot(db, number)
            history = defaultdict(list)
            events = db.execute("SELECT * FROM decisions WHERE review_id = ? ORDER BY id DESC", (number,))
            for entry in events:
                history[entry["finding"]].append(entry)
        for finding in data["result"]["findings"]:
            finding["history"] = history[finding["id"]]
        return snapshot, data

    def home(sources=None, title="", day="", error=None):
        with connect() as db:
            history = db.execute("SELECT id, title, day, saved FROM reviews ORDER BY id DESC LIMIT 25").fetchall()
        return render_template("index.html", history=history, labels=LABELS, heads=HEADERS,
                               sources=sources or {}, title=title, day=day or date.today().isoformat(),
                               error=error), 422 if error else 200

    @app.get("/")
    def index():
        return home()

    @app.post("/reviews")
    def create_review():
        if request.form.get("mode") == "demo":
            title, day = "Демонстрация · Перевод в закупки", "2026-12-25"
            sources = {key: (ROOT / "demo" / f"{key}.csv").read_text(encoding="utf-8") for key in HEADERS}
        else:
            title = request.form.get("title", "").strip()
            day = request.form.get("day", "")
            sources = {key: request.form.get(key, "") for key in HEADERS}
        try:
            if not 1 <= len(title) <= 80 or "\0" in title:
                raise Invalid("Введите название сверки длиной от 1 до 80 символов.")
            result = reconcile(sources, day)
        except Invalid as error:
            return home(sources, title, day, str(error))
        payload = json.dumps({"sources": sources, "result": result}, ensure_ascii=False)
        with connect(write=True) as db:
            cursor = db.execute("INSERT INTO reviews (title, day, saved, payload) VALUES (?, ?, ?, ?)",
                                (title, day, timestamp(), payload))
            number = cursor.lastrowid
        return redirect(url_for("show_review", number=number), code=303)

    @app.get("/reviews/<int:number>/edit")
    def edit(number):
        with connect() as db:
            snapshot, data = get_snapshot(db, number)
        return home(data["sources"], snapshot["title"], snapshot["day"])

    @app.get("/reviews/<int:number>")
    def show_review(number):
        snapshot, data = report(number)
        findings = data["result"]["findings"]
        person = request.args.get("person", "").strip()[:60]
        category = request.args.get("category", "")
        if category and category not in STATUSES:
            abort(404)
        rows = [row for row in findings if (not person or person == row["person"])
                and (not category or category == row["status"])]
        counts = Counter(row["status"] for row in findings)
        page = request.args.get("page", 1, type=int)
        pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
        if not 1 <= page <= pages:
            abort(404)
        start = (page - 1) * PAGE_SIZE
        return render_template("review.html", snapshot=snapshot, rows=rows[start:start + PAGE_SIZE],
                               counts=counts, person=person, category=category, page=page, pages=pages,
                               people=len(data["result"]["employees"]), total=len(rows))

    @app.route("/reviews/<int:number>/items/<int:item>", methods=("GET", "POST"))
    def detail(number, item):
        snapshot, data = report(number)
        rows = data["result"]["findings"]
        if not 1 <= item <= len(rows):
            abort(404)
        row = rows[item - 1]
        error = None
        status = 200
        comment = request.form.get("comment", "").strip()
        decision = request.form.get("decision", "")
        if request.method == "POST":
            if row["status"] in {"match", "allowed"}:
                abort(403)
            if decision not in DECISIONS or not 1 <= len(comment) <= 400 or "\0" in comment:
                error, status = "Выберите решение и укажите основание длиной до 400 символов.", 422
            else:
                with connect(write=True) as db:
                    latest = db.execute("SELECT MAX(id) FROM decisions WHERE review_id = ? AND finding = ?",
                                        (number, item)).fetchone()[0]
                    if request.form.get("revision") != str(latest or 0):
                        error, status = "Решение уже изменено. Проверьте обновлённую историю и повторите.", 409
                    else:
                        db.execute("INSERT INTO decisions (review_id, finding, decision, comment, moment) VALUES (?, ?, ?, ?, ?)",
                                   (number, item, decision, comment, timestamp()))
                if not error:
                    return redirect(url_for("detail", number=number, item=item, saved=1), code=303)
                _, data = report(number)
                row = data["result"]["findings"][item - 1]
        return render_template("detail.html", snapshot=snapshot, row=row, comment=comment, decision=decision,
                               error=error, saved=request.args.get("saved") == "1"), status

    @app.get("/reviews/<int:number>/export.csv")
    def export(number):
        snapshot, data = report(number)
        output = StringIO(newline="")
        writer = csv.writer(output, delimiter=";")
        writer.writerow(("Дата сверки", "Сотрудник", "Право или группа", "Статус", "Причина",
                         "Пути назначения", "Основание", "Решение", "Комментарий", "Время решения UTC"))
        for row in data["result"]["findings"]:
            if row["status"] in {"match", "allowed"}:
                continue
            latest = row["history"][0] if row["history"] else None
            values = (snapshot["day"], row["person"], row["right"], STATUSES[row["status"]], row["why"],
                      " | ".join(row["paths"]), " | ".join(row["basis"]),
                      DECISIONS[latest["decision"]] if latest else "Ожидает решения",
                      latest["comment"] if latest else "", latest["moment"] if latest else "")
            writer.writerow(safe_cell(value) for value in values)
        return download(f"review-{number}", output.getvalue())

    @app.get("/templates/<kind>.csv")
    def template(kind):
        if kind not in HEADERS:
            abort(404)
        return download(kind, ",".join(HEADERS[kind]) + "\r\n")

    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def http_error(error):
        messages = {403: "Действие недоступно.", 404: "Сверка или файл не найдены.",
                    413: "Размер запроса слишком большой. Проверьте размер файлов."}
        return render_template("error.html", message=messages[error.code]), error.code

    @app.errorhandler(sqlite3.Error)
    def database_error(error):
        app.logger.error("Ошибка SQLite", exc_info=error)
        return render_template("error.html", message="База недоступна. Проверьте папку данных и повторите."), 503

    return app


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Запустить локальную сверку доступов.")
    cli.add_argument("--data-dir", type=Path, default=ROOT / "data", help="Папка базы данных")
    cli.add_argument("--port", type=int, default=5050, help="Порт приложения")
    args = cli.parse_args()
    with make_server("127.0.0.1", args.port, create_app(args.data_dir), threaded=True) as server:
        print(f"Откройте http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
