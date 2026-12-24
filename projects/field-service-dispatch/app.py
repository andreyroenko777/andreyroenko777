"""Локальное рабочее место диспетчера выездных бригад."""
import argparse
from contextlib import closing, contextmanager
import csv
from datetime import date, datetime, timezone
from io import StringIO
import json
from pathlib import Path
import sqlite3

from flask import abort, Flask, redirect, render_template, request, Response, url_for
from werkzeug.serving import make_server

from planner import (HEADERS, LABELS, LIMITS, Invalid, build_plan, display_time, make_csv,
                     parse_crews, parse_jobs, parse_travel, rows_for, visit_changes)

ROOT = Path(__file__).resolve().parent
JOB_LABELS = {
    "job": "Номер заявки", "point": "Точка", "opens": "Начало окна", "closes": "Конец окна",
    "duration": "Работа, мин", "priority": "Приоритет", "skills": "Навыки",
    "fixed_crew": "Закреплённая бригада", "fixed_start": "Обещанное начало",
}


def create_app(directory):
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / "dispatch.sqlite3"
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=9_000_000, MAX_FORM_MEMORY_SIZE=9_000_000,
                      TRUSTED_HOSTS=["127.0.0.1", "localhost"])
    app.jinja_env.globals.update(hhmm=display_time, job_labels=JOB_LABELS)

    @contextmanager
    def connect():
        with closing(sqlite3.connect(file)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS plans (
                   id INTEGER PRIMARY KEY, title TEXT NOT NULL, day TEXT NOT NULL, saved TEXT NOT NULL,
                   base_id INTEGER REFERENCES plans(id), payload TEXT NOT NULL)""")

    def get_version(plan_id):
        with connect() as db:
            row = db.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
        if row is None:
            abort(404)
        return row, json.loads(row["payload"])

    def import_page(sources=None, form=None, message=None, status=200):
        with connect() as db:
            recent = db.execute("SELECT id, title, day, saved FROM plans ORDER BY id DESC LIMIT 20").fetchall()
        return render_template("index.html", history=recent, sources=sources or {}, form=form or {},
                               today=date.today().isoformat(), labels=LABELS, heads=HEADERS, message=message), status

    def editor_page(settings, sources, crews, rows, error=None):
        return render_template("editor.html", settings=settings, sources=sources, crews=crews, rows=rows or [{}],
                               message=str(error) if error else None, at_row=error.job if error else None), 422 if error else 200

    @app.before_request
    def deny_remote_post():
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if (origin and origin != request.host_url.rstrip("/")) or request.headers.get("Sec-Fetch-Site") == "cross-site":
                abort(403)

    @app.after_request
    def response_headers(response):
        response.headers["Content-Security-Policy"] = "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def settings_from(form):
        title = form.get("title", "").strip()
        day = form.get("day", "")
        if not 1 <= len(title) <= 80 or "\0" in title:
            raise Invalid("Введите название плана длиной от 1 до 80 символов.")
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except ValueError as error:
            raise Invalid("Выберите дату планирования.") from error
        base = form.get("base", "")
        if base:
            if not (base.isascii() and base.isdecimal() and len(base) <= 18):
                raise Invalid("Неверный номер исходной версии.")
            get_version(int(base))
        return {"title": title, "day": day, "base": base}

    @app.get("/")
    def index():
        return import_page()

    @app.post("/prepare")
    def prepare():
        form = request.form
        if form.get("mode") == "demo":
            form = {"title": "Демонстрация · План монтажа", "day": date.today().isoformat()}
            sources = {key: (ROOT / "demo" / f"{key}.csv").read_text(encoding="utf-8") for key in HEADERS}
        else:
            sources = {key: form.get(key, "") for key in HEADERS}
        try:
            settings = settings_from(form)
            crews = parse_crews(rows_for(sources["crews"], "crews"))
            parse_travel(rows_for(sources["travel"], "travel"))
            rows = rows_for(sources["jobs"], "jobs")
        except Invalid as error:
            return import_page(sources, form, str(error), 422)
        return editor_page(settings, sources, crews, rows)

    @app.post("/calculate")
    def calculate():
        form = request.form
        sources = {key: form.get(key, "") for key in ("crews", "travel")}
        rows = []
        crews = {}
        settings = {key: form.get(key, "") for key in ("title", "day", "base")}
        error = None
        try:
            settings = settings_from(form)
            crews = parse_crews(rows_for(sources["crews"], "crews"))
            travel = parse_travel(rows_for(sources["travel"], "travel"))
            columns = [form.getlist(field) for field in HEADERS["jobs"]]
            if any(len(column) > LIMITS["jobs"] for column in columns):
                raise Invalid("В одном плане допускается до 120 заявок.")
            if len({len(column) for column in columns}) != 1:
                raise Invalid("Поля заявок не совпадают. Откройте редактор заново.")
            rows = [dict(zip(HEADERS["jobs"], (value.strip() for value in values))) for values in zip(*columns)]
            rows = [row for row in rows if any(row.values())]
            jobs = parse_jobs(rows, crews)
            outcome = build_plan(crews, jobs, travel)
            sources["jobs"] = make_csv("jobs", rows)
            if settings["base"]:
                _, previous = get_version(int(settings["base"]))
                outcome["changes"] = visit_changes(previous["outcome"], outcome)
        except Invalid as problem:
            error = problem
        if error is not None:
            return editor_page(settings, sources, crews, rows, error)
        payload = json.dumps({"sources": sources, "outcome": outcome}, ensure_ascii=False)
        with connect() as db:
            cursor = db.execute("INSERT INTO plans (title, day, saved, base_id, payload) VALUES (?, ?, ?, ?, ?)",
                                (settings["title"], settings["day"], datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 int(settings["base"]) if settings["base"] else None, payload))
            plan_id = cursor.lastrowid
        return redirect(url_for("show_plan", plan_id=plan_id), code=303)

    @app.get("/plans/<int:plan_id>")
    def show_plan(plan_id):
        version, payload = get_version(plan_id)
        return render_template("plan.html", version=version, result=payload["outcome"], labels=LABELS)

    @app.get("/plans/<int:plan_id>/edit")
    def edit(plan_id):
        version, payload = get_version(plan_id)
        form = {"title": version["title"], "day": version["day"], "base": str(version["id"])}
        if request.args.get("sources") == "1":
            return import_page(payload["sources"], form)
        sources = payload["sources"]
        return editor_page(form, sources, parse_crews(rows_for(sources["crews"], "crews")), rows_for(sources["jobs"], "jobs"))

    @app.get("/plans/<int:plan_id>/export/<kind>.csv")
    def export(plan_id, kind):
        version, payload = get_version(plan_id)
        result = payload["outcome"]
        buffer = StringIO(newline="")
        writer = csv.writer(buffer, delimiter=";")
        if kind in HEADERS:
            return download("source-" + kind, payload["sources"][kind].removeprefix("\ufeff"))
        if kind == "unassigned":
            writer.writerow(("Дата", "Заявка", "Точка", "Причина"))
            writer.writerows((version["day"], job["job"], job["point"], " ".join(job["reasons"])) for job in result["unassigned"])
        elif kind == "routes":
            writer.writerow(("Дата", "Бригада", "Остановка", "Заявка", "Точка", "Прибытие", "Начало", "Конец",
                             "В пути, мин", "Ожидание, мин", "Обещанный визит", "Возврат"))
            for route in result["routes"]:
                for index, visit in enumerate(route["visits"], start=1):
                    writer.writerow((version["day"], route["crew"], index, visit["job"], visit["point"],
                                     display_time(visit["arrival"]), display_time(visit["start"]), display_time(visit["end"]),
                                     visit["drive"], visit["wait"], "Да" if visit["fixed"] else "Нет", display_time(route["return_at"])))
        else:
            abort(404)
        return download(kind, buffer.getvalue())

    @app.get("/templates/<kind>.csv")
    def sample(kind):
        if kind not in HEADERS:
            abort(404)
        return download(kind, make_csv(kind, []))

    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def http_error(error):
        messages = {403: "Откройте приложение напрямую и повторите действие.",
                    404: "План или файл не найден.", 413: "Размер запроса слишком большой."}
        return render_template("error.html", message=messages[error.code]), error.code

    @app.errorhandler(sqlite3.Error)
    def data_error(error):
        app.logger.error("Ошибка SQLite", exc_info=error)
        return render_template("error.html", message="Не удалось открыть историю. Проверьте доступ к папке данных."), 503

    return app


def download(kind, data):
    return Response("\ufeff" + data, mimetype="text/csv", headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'})


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Запустить рабочее место диспетчера.")
    cli.add_argument("--data-dir", type=Path, default=ROOT / "data", help="Папка базы данных")
    cli.add_argument("--port", type=int, default=5050, help="Порт приложения")
    args = cli.parse_args()
    with make_server("127.0.0.1", args.port, create_app(args.data_dir), threaded=True) as server:
        print(f"Откройте http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
