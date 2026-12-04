"""Локальный редактор загрузок и дашборд сроков согласования."""

import argparse
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from journal import inspect, parse_time, utc_now
from warehouse import Warehouse

ROOT = Path(__file__).resolve().parent
LIMIT = 4_000_000
Stage = Literal["LEAD_REVIEW", "FINANCE_REVIEW"]


class Upload(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=2_000_000)
    as_of: str | None = Field(default=None, max_length=40)


def error(status, message):
    return JSONResponse({"message": message}, status_code=status)


def check_dates(start, end):
    if start and end and start > end:
        raise HTTPException(422, "Начало периода должно быть раньше окончания или совпадать с ним.")


def create_app(path):
    warehouse = Warehouse(path)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "")
        hostname = host.split(":")[0]
        if hostname not in {"127.0.0.1", "localhost"}:
            return error(403, "Откройте приложение по локальному адресу из терминала.")
        if request.headers.get("origin", f"http://{host}") != f"http://{host}":
            return error(403, "Обновите локальную страницу и повторите действие.")
        if request.method == "POST":
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return error(415, "Ожидается загрузка из интерфейса приложения.")
            length = request.headers.get("content-length", "")
            if not length.isascii() or not length.isdecimal() or len(length) > 8 or int(length) > LIMIT:
                return error(413, "Файл слишком большой для загрузки.")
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
        return error(422, "Проверьте параметры запроса, формат даты и размер файла.")

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    @app.get("/api/example")
    def example():
        return {"name": "Вымышленный журнал согласования", "as_of": "2026-11-18T16:00:00Z",
                "text": (ROOT / "examples" / "approval-events.csv").read_text(encoding="utf-8")}

    @app.get("/api/imports")
    def history():
        return warehouse.imports()

    @app.post("/api/imports", status_code=201)
    def create(upload: Upload):
        name = upload.name.strip()
        if not name:
            raise HTTPException(422, "Укажите название загрузки.")
        try:
            as_of = parse_time(upload.as_of) if upload.as_of else utc_now()
            events, quality = inspect(upload.text, as_of)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"id": warehouse.add(name, as_of, events, quality)}

    @app.get("/api/imports/{identifier}")
    def report(identifier: UUID, stage: Stage | None = None, start: date | None = None,
               end: date | None = None, page: Annotated[int, Query(ge=1, le=300)] = 1):
        check_dates(start, end)
        result = warehouse.report(identifier, stage, start, end, page)
        if result is None:
            raise HTTPException(404, "Загрузка не найдена.")
        return result

    @app.get("/api/imports/{identifier}/requests/{request_id}")
    def timeline(identifier: UUID, request_id: str):
        result = warehouse.timeline(identifier, request_id)
        if not result:
            raise HTTPException(404, "Заявка не найдена в обработанных событиях.")
        return result

    @app.get("/api/imports/{identifier}/export")
    def export(identifier: UUID, stage: Stage | None = None, start: date | None = None,
               end: date | None = None):
        check_dates(start, end)
        result = warehouse.export(identifier, stage, start, end)
        if result is None:
            raise HTTPException(404, "Загрузка не найдена.")
        return Response(result, media_type="text/csv", headers={
            "Content-Disposition": "attachment; filename=approval-stage-episodes.csv",
        })

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Дашборд сроков обработки заявок")
    parser.add_argument("--port", type=int, default=8731)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    uvicorn.run(create_app(args.data_dir / "sla.duckdb"), host="127.0.0.1", port=args.port)
