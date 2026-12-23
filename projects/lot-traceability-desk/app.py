"""Интерфейс склада и контроля качества."""
import argparse
import csv
from datetime import timedelta
from functools import wraps
from getpass import getpass
from io import StringIO
import os
from pathlib import Path
import secrets
import sqlite3
from threading import Lock
from time import monotonic

from flask import abort, Flask, g, redirect, render_template, request, Response, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.serving import make_server

from events import Conflict, HEADER, LABELS, MAX_FILE, RuleError, code
from store import ROLES, Store

ROOT = Path(__file__).resolve().parent


def local_secret(directory):
    path = directory / "session.key"
    try:
        with path.open("x", encoding="ascii") as file:
            file.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    return path.read_text(encoding="ascii").strip()


def csv_export(filename, headings, rows):
    buffer = StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(headings)
    for row in rows:
        writer.writerow(
            "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for value in row
        )
    return Response("\ufeff" + buffer.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
    })


def access(*roles):
    def decorate(view):
        @wraps(view)
        def allowed(*args, **kwargs):
            if g.user is None:
                return redirect(url_for("login"), code=303)
            if roles and g.user["role"] not in (*roles, "admin"):
                abort(403)
            return view(*args, **kwargs)
        return allowed
    return decorate


def create_app(directory=None):
    if directory is None:
        directory = Path(os.environ.get("LOT_DATA_DIR", str(ROOT / "data")))
    directory.mkdir(parents=True, exist_ok=True)
    warehouse = Store(directory / "warehouse.sqlite3")
    app = Flask(__name__)
    secret = os.environ.get("LOT_SECRET") or local_secret(directory)
    trusted_hosts = [host.strip() for host in os.environ.get("LOT_HOSTS", "127.0.0.1,localhost").split(",") if host.strip()]
    app.config.update(
        SECRET_KEY=secret, MAX_CONTENT_LENGTH=MAX_FILE + 16 * 1024, TRUSTED_HOSTS=trusted_hosts,
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=os.environ.get("LOT_HTTPS") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8), SESSION_REFRESH_EACH_REQUEST=False,
    )
    app.jinja_env.globals.update(roles=ROLES, event_labels=LABELS)
    attempts = {}
    attempts_lock = Lock()
    dummy_hash = generate_password_hash(secrets.token_urlsafe(24))

    @app.before_request
    def load_user():
        username = session.get("username")
        account = warehouse.account(username) if username else None
        g.user = account if account and account["revision"] == session.get("revision") else None
        g.csrf = session.get("csrf")
        if g.csrf is None:
            g.csrf = session["csrf"] = secrets.token_urlsafe(32)
        if request.method == "POST":
            supplied = request.form.get("csrf", "")
            if not supplied.isascii() or not secrets.compare_digest(g.csrf, supplied):
                abort(403)

    @app.after_request
    def response_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/login", methods=("GET", "POST"))
    def login():
        if request.method == "GET":
            return render_template("login.html")
        address = request.remote_addr or "-"
        cutoff = monotonic()
        with attempts_lock:
            for origin in [key for key, entry in attempts.items() if entry[1] <= cutoff]:
                del attempts[origin]
            if address not in attempts and len(attempts) >= 1024:
                return render_template("login.html", error="Подождите минуту и попробуйте войти снова."), 429
            count, expiry = attempts.get(address, (0, cutoff + 60))
            if count >= 8:
                return render_template("login.html", error="Слишком много попыток. Подождите минуту."), 429
            attempts[address] = (count + 1, expiry)
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = warehouse.account(username) if len(username) <= 60 else None
        authenticated = 12 <= len(password) <= 128 and check_password_hash(user["password"] if user else dummy_hash, password)
        if not (user and authenticated):
            return render_template("login.html", error="Проверьте имя пользователя и пароль."), 401
        with attempts_lock:
            attempts.pop(address, None)
        session.clear()
        session.update(username=user["username"], revision=user["revision"])
        session.permanent = True
        return redirect(url_for("index"), code=303)

    @app.post("/logout")
    @access()
    def logout():
        session.clear()
        return redirect(url_for("login"), code=303)

    def home_page(*, error=None, status=200):
        lot = request.args.get("lot", "").strip()[:60]
        sku = request.args.get("sku", "").strip()[:60]
        total, stock, more, incidents, events = warehouse.home(lot, sku)
        return render_template("index.html", total=total, stock=stock, more=more, incidents=incidents, events=events,
                               lot_filter=lot, sku_filter=sku, error=error,
                               added=request.args.get("added", type=int), skipped=request.args.get("skipped", type=int)), status

    @app.get("/")
    @access()
    def index():
        return home_page()

    @app.post("/import")
    @access("warehouse")
    def ingest():
        try:
            if request.form.get("demo") == "1":
                raw = (ROOT / "demo" / "events.csv").read_bytes()
            else:
                file = request.files.get("events")
                if file is None or not file.filename:
                    raise RuleError("Выберите CSV со складскими операциями.")
                raw = file.stream.read(MAX_FILE + 1)
            added, skipped = warehouse.ingest(raw, g.user["username"])
        except RuleError as error:
            return home_page(error=str(error), status=409 if isinstance(error, Conflict) else 422)
        return redirect(url_for("index", added=added, skipped=skipped), code=303)


    @app.get("/movements")
    @access()
    def movement_log():
        reference = request.args.get("reference", "").strip()[:60]
        sku = request.args.get("sku", "").strip()[:60]
        kind = request.args.get("kind", "")
        if kind and kind not in LABELS:
            abort(404)
        if request.args.get("export") == "1":
            rows = (
                (row["id"], row["occurred"], LABELS[row["kind"]], *row[3:])
                for row in warehouse.movements(reference, kind, sku)
            )
            return csv_export("movements.csv", ("Событие", "Время UTC", "Операция", "Артикул", "Документ",
                              "Исполнитель", "Партия-источник", "Склад-источник", "Целевая партия", "Целевой склад",
                              "Количество"), rows)
        page = request.args.get("page", 1, type=int)
        if not 1 <= page <= 1_000_000:
            abort(404)
        rows = list(warehouse.movements(reference, kind, sku, page))
        return render_template("movements.html", rows=rows[:50], more=len(rows) > 50, page=page,
                               reference=reference, kind=kind, sku=sku)

    @app.get("/template.csv")
    @access()
    def template():
        return csv_export("events-template.csv", HEADER, ())

    @app.get("/trace")
    @access()
    def trace():
        lot = request.args.get("lot", "").strip()[:60]
        shipment = request.args.get("shipment", "").strip()[:60]
        direction = "back" if request.args.get("direction") == "back" else "forward"
        results = warehouse.trace(lot, direction) if lot else ([], [], [], [], [])
        lots, edges, stock, shipments, holds = results
        origins = warehouse.shipment_origins(shipment) if shipment else []
        if request.args.get("export") == "1" and (lot or shipment):
            if shipment:
                return csv_export("origins.csv", ("Событие", "Документ", "Отгруженная партия", "Исходная партия", "Приход"), origins)
            rows = (
                [("Партия", row["lot"], row["sku"], row["reference"], None, None) for row in lots] +
                [("Связь", row["source"], row["target"], row["event_id"], None, None) for row in edges] +
                [("Остаток", row["lot"], row["location"], "", row["quantity"], row["holds"]) for row in stock] +
                [("Отгрузка", row["id"], row["reference"], row["occurred"], row["quantity"], None) for row in shipments]
            )
            return csv_export("trace.csv", ("Тип", "Партия или событие", "Связанная запись", "Документ или время", "Количество", "Карантинов"), rows)
        return render_template("trace.html", lot=lot, direction=direction, shipment=shipment, lots=lots, edges=edges,
                               stock=stock, shipments=shipments, origins=origins, holds=holds,
                               error=request.args.get("error", "")[:400])

    def incident_page(incident_id, *, error=None, status=200):
        result = warehouse.incident(incident_id)
        if result is None:
            abort(404)
        incident, lots, tasks, history = result
        return render_template("incident.html", incident=incident, lots=lots, tasks=tasks, history=history,
                               error=error, draft_task=request.form.get("task", ""),
                               draft_result=request.form.get("result", ""), draft_reason=request.form.get("reason", "")), status

    @app.post("/incidents")
    @access("quality")
    def open_incident():
        lot = request.form.get("lot", "").strip()
        try:
            incident = warehouse.open_incident(code(lot, "Партия"), request.form.get("reason", ""), g.user["username"])
        except RuleError as error:
            return redirect(url_for("trace", lot=lot[:60], error=str(error)), code=303)
        return redirect(url_for("show_incident", incident_id=incident), code=303)

    @app.get("/incidents/<int:incident_id>")
    @access()
    def show_incident(incident_id):
        return incident_page(incident_id)

    @app.post("/incidents/<int:incident_id>/tasks")
    @access("quality")
    def complete_task(incident_id):
        try:
            warehouse.complete_task(incident_id, request.form.get("task", ""), request.form.get("result", ""), g.user["username"])
        except LookupError:
            abort(404)
        except RuleError as error:
            return incident_page(incident_id, error=str(error), status=409 if isinstance(error, Conflict) else 422)
        return redirect(url_for("show_incident", incident_id=incident_id), code=303)

    @app.post("/incidents/<int:incident_id>/close")
    @access("quality")
    def close_incident(incident_id):
        try:
            warehouse.close_incident(incident_id, request.form.get("reason", ""), g.user["username"])
        except LookupError:
            abort(404)
        except RuleError as error:
            return incident_page(incident_id, error=str(error), status=409 if isinstance(error, Conflict) else 422)
        return redirect(url_for("show_incident", incident_id=incident_id), code=303)

    @app.get("/incidents/<int:incident_id>/<kind>.csv")
    @access()
    def incident_export(incident_id, kind):
        result = warehouse.incident(incident_id)
        if result is None:
            abort(404)
        _, lots, tasks, history = result
        if kind == "stock":
            titles = ("Партия", "Артикул", "Склад", "Остаток", "Число открытых карантинов")
            rows = ((row["lot"], row["sku"], row["location"], row["quantity"] or 0, row["holds"]) for row in lots)
        elif kind == "shipments":
            titles = ("Событие", "Документ", "Время UTC", "Потенциально затронуто", "Результат", "Проверено UTC", "Исполнитель")
            rows = ((row["event_id"], row["reference"], row["occurred"], row["quantity"],
                     row["result"], row["completed"], row["actor"]) for row in tasks)
        elif kind == "audit":
            titles = ("Операция", "Основание", "Время UTC", "Исполнитель")
            rows = ((row["action"], row["note"], row["moment"], row["actor"]) for row in history)
        else:
            abort(404)
        return csv_export(f"incident-{incident_id}-{kind}.csv", titles, rows)

    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def http_error(error):
        text = {403: "Нет доступа к действию. Откройте страницу заново и проверьте свою роль.",
                404: "Запись или файл не найдены.", 413: "Размер запроса слишком большой."}
        return render_template("error.html", message=text[error.code]), error.code

    @app.errorhandler(sqlite3.Error)
    def storage_error(error):
        app.logger.error("Ошибка базы данных", exc_info=error)
        return render_template("error.html", message="База данных временно недоступна. Повторите действие."), 503

    return app


def main():
    parser = argparse.ArgumentParser(description="Складские партии и карантин.")
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("LOT_DATA_DIR", str(ROOT / "data"))),
                        help="Папка базы данных")
    commands = parser.add_subparsers(dest="command", required=True)
    server = commands.add_parser("serve", help="Запустить приложение на этом компьютере")
    server.add_argument("--port", type=int, default=5050)
    user = commands.add_parser("user", help="Создать аккаунт или изменить пароль и роль")
    user.add_argument("username")
    user.add_argument("role", choices=ROLES.keys())
    backup = commands.add_parser("backup", help="Сохранить резервную копию базы SQLite")
    backup.add_argument("destination", type=Path)
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        if args.command == "serve":
            with make_server("127.0.0.1", args.port, create_app(args.data_dir), threaded=True) as app:
                print(f"Откройте http://127.0.0.1:{app.server_port}", flush=True)
                try:
                    app.serve_forever()
                except KeyboardInterrupt:
                    pass
        elif args.command == "user":
            first = getpass("Пароль (от 12 символов): ")
            if first != getpass("Повторите пароль: "):
                raise RuleError("Пароли различаются.")
            Store(args.data_dir / "warehouse.sqlite3").set_account(args.username, first, args.role)
            print("Учётная запись сохранена.")
        else:
            Store(args.data_dir / "warehouse.sqlite3").backup(args.destination)
            print(f"Резервная копия сохранена в {args.destination}.")
    except (RuleError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"Действие не завершено. {error}\n")


if __name__ == "__main__":
    main()
