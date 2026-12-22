"""Рабочее место обработки возвратов в браузере."""
import argparse
import csv
from io import StringIO
from pathlib import Path
import sqlite3

from flask import abort, Flask, redirect, render_template, request, Response, url_for
from werkzeug.serving import make_server

from returns import Conflict, HEADER, Ledger, RuleError, STATUSES, TRANSITIONS, identifier, units

ROOT = Path(__file__).resolve().parent
FILE_LIMIT = 600 * 1024


def quantity_fields(form):
    return {key.removeprefix("quantity."): form[key].strip() for key in form if key.startswith("quantity.")}


def csv_response(filename, content):
    return Response("\ufeff" + content, mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
    })


def create_app(directory):
    directory.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(directory / "returns.sqlite3")
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=FILE_LIMIT + 16 * 1024, MAX_FORM_PARTS=3200,
                      TRUSTED_HOSTS=["127.0.0.1", "localhost"])
    app.jinja_env.globals["statuses"] = STATUSES

    @app.before_request
    def verify_local_post():
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if (origin and origin != request.host_url.rstrip("/")) or request.headers.get("Sec-Fetch-Site") == "cross-site":
                abort(403)

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    def dashboard(order="", status="", *, error=None, code=200, quantities=None, reason=""):
        orders, cases, lines = ledger.dashboard(order, status)
        added = request.args.get("added", type=int)
        skipped = request.args.get("skipped", type=int)
        return render_template("index.html", orders=orders, cases=cases, lines=lines,
                               order=order, status=status, error=error, added=added, skipped=skipped,
                               quantities=quantities or {}, reason=reason), code

    def case_page(case_id, *, error=None, code=200, quantities=None, action="", note=""):
        data = ledger.details(case_id)
        if data is None:
            abort(404)
        case, lines, history = data
        return render_template("case.html", case=case, lines=lines, history=history, error=error,
                               quantities=quantities or {}, action=action, note=note,
                               success=request.args.get("saved") == "1"), code

    @app.get("/")
    def index():
        order = request.args.get("order", "").strip()
        status = request.args.get("status", "")
        if len(order) > 60 or (status and status not in STATUSES):
            return dashboard(error="Проверьте номер заказа и фильтр.", code=422)
        return dashboard(order, status)

    @app.post("/import")
    def import_shipments():
        try:
            if request.form.get("demo") == "1":
                raw = (ROOT / "demo" / "shipments.csv").read_bytes()
            else:
                file = request.files.get("shipments")
                if file is None or not file.filename:
                    raise RuleError("Выберите CSV с отгруженными позициями.")
                raw = file.stream.read(FILE_LIMIT + 1)
            if len(raw) > FILE_LIMIT:
                raise RuleError("Максимальный размер файла — 600 КиБ.")
            added, skipped = ledger.import_shipments(raw)
        except RuleError as error:
            return dashboard(error=str(error), code=409 if isinstance(error, Conflict) else 422)
        return redirect(url_for("index", added=added, skipped=skipped), code=303)

    @app.post("/requests")
    def open_case():
        order = request.form.get("order", "").strip()
        reason = request.form.get("reason", "")
        raw = quantity_fields(request.form)
        try:
            identifier(order, "Номер заказа")
            amounts = {}
            for line, value in raw.items():
                if value:
                    amount = units(value, f"Позиция «{line}»")
                    if amount:
                        amounts[line] = amount
            case_id = ledger.new_request(order, reason, amounts)
        except RuleError as error:
            return dashboard(order, error=str(error), code=422, quantities=raw, reason=reason)
        return redirect(url_for("show_case", case_id=case_id, saved=1), code=303)

    @app.get("/requests/<int:case_id>")
    def show_case(case_id):
        return case_page(case_id)

    @app.post("/requests/<int:case_id>/<action>")
    def change_case(case_id, action):
        if action not in TRANSITIONS:
            abort(404)
        raw = quantity_fields(request.form)
        note = request.form.get("note", "")
        try:
            ledger.transition(case_id, action, note=note, amounts=raw)
        except LookupError:
            abort(404)
        except RuleError as error:
            return case_page(case_id, error=str(error), code=409 if isinstance(error, Conflict) else 422,
                             quantities=raw, action=action, note=note)
        return redirect(url_for("show_case", case_id=case_id, saved=1), code=303)

    @app.get("/template.csv")
    def download_template():
        return csv_response("shipments-template.csv", ",".join(HEADER) + "\r\n")

    @app.get("/registry.csv")
    def download_registry():
        buffer = StringIO(newline="")
        writer = csv.writer(buffer, delimiter=";")
        writer.writerow(("Заявка", "Заказ", "Строка", "Артикул", "Статус", "Запрошено", "Принято",
                         "Доступно сейчас", "Создана (UTC)", "Последнее действие (UTC)"))
        for row in ledger.registry():
            writer.writerow((*row[:4], STATUSES[row["status"]], *row[5:]))
        return csv_response("returns-registry.csv", buffer.getvalue())

    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def http_error(error):
        messages = {403: "Откройте приложение напрямую и повторите действие.",
                    404: "Заявка или файл не найдены.", 413: "Размер запроса слишком большой."}
        return render_template("error.html", message=messages[error.code]), error.code

    @app.errorhandler(sqlite3.Error)
    def database_error(error):
        app.logger.error("Ошибка SQLite", exc_info=error)
        return render_template("error.html", message="Не удалось завершить действие. Проверьте доступ к базе и повторите."), 503

    return app


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Запустить рабочее место обработки возвратов.")
    cli.add_argument("--port", type=int, default=5050, help="Порт приложения")
    cli.add_argument("--data-dir", type=Path, default=ROOT / "data", help="Папка базы данных")
    args = cli.parse_args()
    with make_server("127.0.0.1", args.port, create_app(args.data_dir), threaded=True) as server:
        print(f"Откройте http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
