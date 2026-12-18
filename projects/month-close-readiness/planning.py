"""Проверка зависимостей и расчёт прогноза по задачам закрытия."""
from dataclasses import dataclass
import csv
from datetime import datetime, timedelta, timezone
from graphlib import CycleError, TopologicalSorter
from io import StringIO
import re

HEADER = ("id", "task", "owner", "status", "remaining_minutes", "depends_on", "completed_at")
STATES = {"todo": "К старту", "doing": "В работе", "done": "Завершено"}
ZERO = timedelta()


@dataclass(frozen=True)
class Task:
    id: str
    task: str
    owner: str
    status: str
    remaining: timedelta
    dependencies: tuple[str, ...]
    completed: datetime | None


def moment(value, label):
    pattern = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})"
    if re.fullmatch(pattern, value) and 2000 <= int(value[:4]) <= 2099:
        try:
            return datetime.fromisoformat(value).astimezone(timezone.utc)
        except ValueError:
            pass
    raise ValueError(f"{label}. Укажите дату и время ISO 8601 с секундами и часовым поясом.")


def read_tasks(raw, snapshot):
    if len(raw.encode("utf-8")) > 225_000:
        raise ValueError("CSV должен занимать до 225 КБ.")
    raw = raw.removeprefix("\ufeff").strip()
    if not raw:
        raise ValueError("Добавьте план закрытия месяца.")
    delimiter = ";" if ";" in raw.splitlines()[0] else ","
    reader = csv.reader(StringIO(raw, newline=""), delimiter=delimiter, strict=True)
    tasks = {}
    try:
        if tuple(value.strip() for value in next(reader, [])) != HEADER:
            raise ValueError("Заголовок должен совпадать с шаблоном CSV.")
        for row in reader:
            if not any(value.strip() for value in row):
                continue
            if len(row) != len(HEADER):
                raise ValueError("Проверьте количество полей.")
            fields = [value.strip() for value in row]
            if any(len(value) > 400 or any(ord(char) < 32 for char in value) for value in fields):
                raise ValueError("Проверьте длину полей и управляющие символы.")
            identifier, title, owner, status, duration, linked, timestamp = fields
            if not all((identifier, title, owner)) or "|" in identifier or identifier in tasks:
                raise ValueError("ID должен быть уникальным и без символа |. Заполните задачу и владельца.")
            if status not in STATES:
                raise ValueError("Поле status принимает todo, doing или done.")
            if not re.fullmatch(r"[0-9]{1,5}", duration) or int(duration) > 43200:
                raise ValueError("Укажите остаток работы в минутах от 0 до 43 200.")
            minutes = int(duration)
            if status == "done":
                if minutes:
                    raise ValueError("У завершённой задачи остаток работы равен нулю.")
                completed = moment(timestamp, "Время завершения")
                if completed > snapshot:
                    raise ValueError("Фактическое завершение позже времени снимка.")
            else:
                if not minutes or timestamp:
                    raise ValueError("Для открытой задачи нужен положительный остаток и пустое время завершения.")
                completed = None

            dependencies = tuple(value.strip() for value in linked.split("|")) if linked else ()
            if any(not value for value in dependencies) or len(set(dependencies)) != len(dependencies):
                raise ValueError("Укажите разные ID зависимостей через |.")
            tasks[identifier] = Task(identifier, title, owner, status, timedelta(minutes=minutes),
                                     dependencies, completed)
            if len(tasks) > 500:
                raise ValueError("Добавьте до 500 задач.")
    except (csv.Error, ValueError) as error:
        raise ValueError(f"План, строка {reader.line_num or 1}. {error}") from error
    if not tasks:
        raise ValueError("В CSV нужна хотя бы одна задача.")
    return tasks


def sort_and_validate(tasks):
    dependents = {key: [] for key in tasks}
    for task in tasks.values():
        for key in task.dependencies:
            if key not in tasks:
                raise ValueError(f"У задачи «{task.id}» отсутствует зависимость «{key}».")
            dependents[key].append(task.id)
    try:
        order = tuple(TopologicalSorter({key: tasks[key].dependencies for key in sorted(tasks)}).static_order())
    except CycleError as error:
        raise ValueError("Цикл зависимостей · " + " → ".join(error.args[1])) from error
    for task in tasks.values():
        for key in task.dependencies:
            prerequisite = tasks[key]
            if task.status in {"done", "doing"} and prerequisite.completed is None:
                raise ValueError(f"Задача «{task.id}» отмечена как начатая, но «{key}» ещё открыта.")
            if task.completed is not None and task.completed < prerequisite.completed:
                raise ValueError(f"Задача «{task.id}» завершилась раньше зависимости «{key}».")
    return order, dependents


def minutes(delta):
    value = delta.total_seconds() / 60
    return int(value) if value.is_integer() else round(value, 2)


def forecast(raw, snapshot_text, target_text):
    snapshot = moment(snapshot_text, "Время снимка")
    target = moment(target_text, "Целевой срок")
    tasks = read_tasks(raw, snapshot)
    order, dependents = sort_and_validate(tasks)
    starts, finishes = {}, {}
    for key in order:
        task = tasks[key]
        if task.completed is not None:
            finishes[key] = task.completed
        else:
            starts[key] = max((snapshot, *(finishes[dep] for dep in task.dependencies)))
            finishes[key] = starts[key] + task.remaining

    finish = max(finishes.values())
    latest = {}
    for key in reversed(order):
        if key in starts:
            finish_limit = min((finish, *(latest[child] for child in dependents[key])))
            latest[key] = finish_limit - tasks[key].remaining
    critical = {key for key, start in starts.items() if latest[key] - start == ZERO}

    rows = []
    for key in order:
        task = tasks[key]
        blockers = [tasks[ref] for ref in task.dependencies if ref in starts]
        state = "Заблокировано" if blockers else STATES[task.status]
        critical_from = [ref for ref in task.dependencies if
                         key in critical and ref in critical and finishes[ref] == starts[key]]
        rows.append(dict(
            id=key, task=task.task, owner=task.owner, state=state,
            remaining=minutes(task.remaining),
            dependencies=list(task.dependencies),
            blockers=[f"{item.id} · {item.task} ({item.owner})" for item in blockers],
            start=starts[key].isoformat() if key in starts else "", finish=finishes[key].isoformat(),
            latest=latest[key].isoformat() if key in latest else "",
            slack=minutes(latest[key] - starts[key]) if key in starts else None,
            critical=key in critical, critical_from=critical_from,
        ))
    return dict(rows=rows, snapshot=snapshot.isoformat(), target=target.isoformat(), finish=finish.isoformat(),
                margin=minutes(target - finish), within_target=finish <= target,
                blocked=sum(row["state"] == "Заблокировано" for row in rows), critical=len(critical))
