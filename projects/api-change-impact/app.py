"""Локальный кабинет оценки изменений OpenAPI."""

import argparse
import csv
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from compare import compare

ROOT = Path(__file__).resolve().parent
LIMIT = 4_000_000
SEVERITY = {"breaking": "Несовместимо", "review": "Нужна проверка", "compatible": "Совместимо"}


class Submission(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    old: str = Field(min_length=1, max_length=900_000)
    new: str = Field(min_length=1, max_length=900_000)
    consumers: str = Field(default="", max_length=350_000)


def error(status, message):
    return JSONResponse({"message": message}, status_code=status)


def quoted(field):
    return "'" + field if re.match(r"^\s*[=+@-]", field) else field


def create_app(directory):
    directory.mkdir(parents=True, exist_ok=True)
    db = directory / "reports.sqlite3"

    def query(sql, values=()):
        with closing(sqlite3.connect(db)) as connection, connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(sql, values).fetchall()]

    query("""CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created TEXT NOT NULL, result TEXT NOT NULL
    )""")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "")
        if host.split(":")[0] not in {"127.0.0.1", "localhost"}:
            return error(403, "Откройте приложение по локальному адресу из терминала.")
        if request.headers.get("origin", f"http://{host}") != f"http://{host}":
            return error(403, "Обновите локальную страницу и повторите действие.")
        if request.method == "POST":
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return error(415, "Ожидается запрос из формы сравнения.")
            length = request.headers.get("content-length", "")
            if not length.isascii() or not length.isdecimal() or len(length) > 8 or int(length) > LIMIT:
                return error(413, "Суммарный размер данных для сравнения превышает 4 МБ.")
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'self'; base-uri 'none'; frame-ancestors 'none'"
        return response

    @app.exception_handler(HTTPException)
    async def expected(request, exc):
        return error(exc.status_code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error(422, "Добавьте оба описания OpenAPI и проверьте размер полей.")

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    @app.get("/api/example")
    def example():
        folder = ROOT / "examples"
        return {"name": "Вымышленный сервис учебной записи",
                "old": (folder / "before.yaml").read_text(encoding="utf-8"),
                "new": (folder / "after.json").read_text(encoding="utf-8"),
                "consumers": (folder / "consumers.csv").read_text(encoding="utf-8")}

    @app.get("/api/reports")
    def history():
        return query("SELECT id, name, created FROM reports ORDER BY id DESC LIMIT 50")

    @app.post("/api/reports", status_code=201)
    def create(submission: Submission):
        name = submission.name.strip()
        if not name or not submission.old.strip() or not submission.new.strip():
            raise HTTPException(422, "Укажите название сравнения и добавьте обе версии OpenAPI.")
        try:
            result = compare(submission.old, submission.new, submission.consumers)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False)
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return query("INSERT INTO reports (name, created, result) VALUES (?, ?, ?) RETURNING id",
                     (name, created, payload))[0]

    def read_report(identifier):
        rows = query("SELECT * FROM reports WHERE id = ?", (identifier,))
        if not rows:
            raise HTTPException(404, "Отчёт не найден.")
        row = rows[0]
        row["result"] = json.loads(row["result"])
        return row

    @app.get("/api/reports/{identifier}")
    def report(identifier: int):
        return read_report(identifier)

    @app.get("/api/reports/{identifier}/export")
    def download(identifier: int):
        result = read_report(identifier)["result"]
        stream = StringIO(newline="")
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(["Метод", "Путь", "Влияние", "Раздел", "Что изменилось", "Потребители", "Проверка перед релизом"])
        for change in result["changes"]:
            writer.writerow(map(quoted, (change["method"], change["path"], SEVERITY[change["level"]],
                                        change["area"], change["message"],
                                        ", ".join(change["consumers"]) or "Не указаны", change["acceptance"])))
        for change in result["unmatched"]:
            writer.writerow(map(quoted, (change["method"], change["path"], "Нужна проверка", "Справочник",
                                        "Операция отсутствует в обеих версиях.", ", ".join(change["consumers"]),
                                        "Проверить метод и путь в справочнике потребителей.")))
        return Response("\ufeff" + stream.getvalue(), media_type="text/csv", headers={
            "Content-Disposition": "attachment; filename=api-impact.csv",
        })

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Карта влияния изменений API")
    parser.add_argument("--port", type=int, default=8732)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    uvicorn.run(create_app(args.data_dir), host="127.0.0.1", port=args.port)
