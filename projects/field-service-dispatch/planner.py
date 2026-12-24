"""Контракты диспетчера и детерминированная вставка выездов в маршруты."""
import csv
from dataclasses import dataclass
from io import StringIO
import re

HEADERS = {
    "crews": ("crew", "start", "end", "start_point", "end_point", "skills"),
    "jobs": ("job", "point", "opens", "closes", "duration", "priority", "skills", "fixed_crew", "fixed_start"),
    "travel": ("origin", "destination", "minutes"),
}
LABELS = {"crews": "Смены бригад", "jobs": "Заявки", "travel": "Матрица времени в пути"}
LIMITS = {"crews": 24, "jobs": 120, "travel": 25_000}
MAX_FILE = 1_500_000
CODE = re.compile(r"[\w][\w.-]{0,59}")
TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00")
FAILURES = {
    "arc": "В матрице отсутствует одно из нужных направлений.",
    "window": "Обслуживание выходит за окно заявки.",
    "fixed": "Вставка сдвигает обещанный визит.",
    "shift": "Бригада не успевает вернуться до конца смены.",
}


class Invalid(ValueError):
    """Проверка данных или невыполнимых обещанных визитов."""

    def __init__(self, message, job=None):
        super().__init__(message)
        self.job = job


@dataclass(frozen=True)
class Crew:
    id: str
    start: int
    end: int
    origin: str
    destination: str
    skills: frozenset[str]


@dataclass(frozen=True)
class Job:
    id: str
    point: str
    opens: int
    closes: int
    duration: int
    priority: int
    skills: frozenset[str]
    fixed_crew: str
    fixed_start: int | None


@dataclass(frozen=True)
class Failure:
    kind: str
    job: str
    message: str


def rows_for(source, kind):
    label = LABELS[kind]
    source = source.removeprefix("\ufeff")
    if len(source.encode("utf-8")) > MAX_FILE:
        raise Invalid(f"{label}. Максимальный размер файла — 1,5 МБ.")
    first_line = source.partition("\n")[0]
    delimiter = ";" if ";" in first_line and "," not in first_line else ","
    reader = csv.reader(StringIO(source, newline=""), delimiter=delimiter, strict=True)
    parsed = []
    try:
        if tuple(value.strip() for value in next(reader, [])) != HEADERS[kind]:
            columns = ", ".join(HEADERS[kind])
            raise Invalid(f"{label}. Используйте заголовок из шаблона: {columns}.")
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not row:
                continue
            if len(parsed) >= LIMITS[kind]:
                raise Invalid(f"{label}. Допустимо до {LIMITS[kind]} строк.")
            if len(row) != len(HEADERS[kind]):
                raise Invalid(f"{label}, строка {line}. Проверьте число столбцов.")
            parsed.append(dict(zip(HEADERS[kind], (value.strip() for value in row))))
    except csv.Error as error:
        raise Invalid(f"{label}, строка {reader.line_num}. Проверьте разделители и кавычки.") from error
    return parsed


def make_csv(kind, rows):
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=HEADERS[kind], lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


def code(value, label, *, optional=False):
    if (optional and not value) or CODE.fullmatch(value):
        return value
    raise Invalid(f"{label}. Используйте от 1 до 60 букв, цифр или знаков _-. Начните с буквы, цифры или _.")


def skills(value, label):
    return frozenset(code(item.strip(), label) for item in value.split("|")) if value else frozenset()


def integer(value, label, lower, upper):
    if not re.fullmatch(r"[0-9]{1,4}", value) or not lower <= int(value) <= upper:
        raise Invalid(f"{label}. Ожидается целое число от {lower} до {upper}.")
    return int(value)


def clock(value, label):
    if not TIME.fullmatch(value):
        raise Invalid(f"{label}. Укажите время в формате ЧЧ:ММ.")
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


def display_time(value):
    return f"{value // 60:02d}:{value % 60:02d}" if value is not None else "—"


def parse_crews(rows):
    crews = {}
    for number, row in enumerate(rows, 1):
        label = f"Смены, запись {number}"
        key = code(row["crew"], f"{label}, бригада")
        if key in crews:
            raise Invalid(f"{label}. Бригада «{key}» уже в списке.")
        start, end = (clock(row[field], f"{label}, смена") for field in ("start", "end"))
        if start >= end:
            raise Invalid(f"{label}. Смена должна начаться до окончания и лежать в одном дне.")
        crews[key] = Crew(key, start, end, code(row["start_point"], f"{label}, выезд"),
                          code(row["end_point"], f"{label}, возврат"), skills(row["skills"], f"{label}, навыки"))
    if not crews:
        raise Invalid("Добавьте хотя бы одну бригаду.")
    return crews


def parse_jobs(rows, crews):
    jobs = {}
    if len(rows) > LIMITS["jobs"]:
        raise Invalid(f"В одном плане допускается до {LIMITS['jobs']} заявок.")
    for number, row in enumerate(rows, 1):
        label = f"Заявка {number}"
        try:
            key = code(row["job"], f"{label}, номер")
            if key in jobs:
                raise Invalid(f"{label}. Номер «{key}» уже используется.")
            opens = clock(row["opens"], f"{label}, открытие")
            closes = clock(row["closes"], f"{label}, закрытие")
            duration = integer(row["duration"], f"{label}, длительность", 1, 1440)
            if duration > closes - opens:
                raise Invalid(f"{label}. Работа длится дольше окна клиента.")
            fixed_crew = row["fixed_crew"]
            fixed_start = row["fixed_start"]
            if bool(fixed_crew) != bool(fixed_start) or (fixed_crew and fixed_crew not in crews):
                raise Invalid(f"{label}. Для обещанного визита выберите существующую бригаду и укажите время.")
            jobs[key] = Job(key, code(row["point"], f"{label}, точка"), opens, closes, duration,
                            integer(row["priority"], f"{label}, приоритет", 1, 9),
                            skills(row["skills"], f"{label}, навыки"), fixed_crew,
                            clock(fixed_start, f"{label}, обещанное время") if fixed_start else None)
        except Invalid as error:
            raise Invalid(str(error), number - 1) from error
    if not jobs:
        raise Invalid("Добавьте хотя бы одну заявку.")
    return jobs


def parse_travel(rows):
    travel = {}
    for number, row in enumerate(rows, 1):
        label = f"Матрица времени, запись {number}"
        origin = code(row["origin"], f"{label}, откуда")
        destination = code(row["destination"], f"{label}, куда")
        key = (origin, destination)
        minutes = integer(row["minutes"], label, 0, 1440)
        if key in travel or (origin == destination and minutes):
            raise Invalid(f"{label}. Проверьте повтор направления или ненулевую дорогу между одинаковыми точками.")
        travel[key] = minutes
    return travel


def simulate(crew, route, travel):
    if not route:
        return {"crew": crew.id, "visits": [], "drive": 0, "return_at": None, "start": crew.start, "end": crew.end}
    at, point = crew.start, crew.origin
    drive = 0
    visits = []
    for job in route:
        leg = 0 if point == job.point else travel.get((point, job.point))
        if leg is None:
            return Failure("arc", job.id, f"Нет времени в пути «{point} → {job.point}» к заявке «{job.id}».")
        arrival = at + leg
        start = max(arrival, job.opens)
        if job.fixed_start is not None:
            if start > job.fixed_start:
                time = display_time(job.fixed_start)
                return Failure("fixed", job.id, f"К заявке «{job.id}» бригада не успевает к обещанному времени {time}.")
            start = job.fixed_start
        end = start + job.duration
        if end > job.closes:
            return Failure("window", job.id, f"Работа по заявке «{job.id}» не помещается в окно клиента.")
        if end > crew.end:
            return Failure("shift", job.id, f"Работа по заявке «{job.id}» выходит за смену.")
        visits.append({"job": job.id, "point": job.point, "arrival": arrival, "start": start, "end": end,
                       "drive": leg, "wait": start - arrival, "fixed": job.fixed_start is not None})
        at, point = end, job.point
        drive += leg
    leg = 0 if point == crew.destination else travel.get((point, crew.destination))
    if leg is None:
        return Failure("arc", route[-1].id, f"Нет времени для возвращения «{point} → {crew.destination}».")
    if at + leg > crew.end:
        return Failure("shift", route[-1].id, f"Возвращение «{point} → {crew.destination}» не помещается в смену.")
    return {"crew": crew.id, "visits": visits, "drive": drive + leg, "return_at": at + leg,
            "start": crew.start, "end": crew.end}


def build_plan(crews, jobs, travel):
    routes = {key: [] for key in sorted(crews)}
    evaluations = {}
    order = {key: index for index, key in enumerate(jobs)}
    for job in jobs.values():
        if job.fixed_crew:
            crew = crews[job.fixed_crew]
            if not job.skills <= crew.skills:
                raise Invalid(f"У бригады «{crew.id}» нет нужных навыков для заявки «{job.id}».", order[job.id])
            routes[crew.id].append(job)
    for key, route in routes.items():
        route.sort(key=lambda job: (job.fixed_start, job.id))
        evaluated = simulate(crews[key], route, travel)
        if isinstance(evaluated, Failure):
            raise Invalid(f"Бригада «{key}». {evaluated.message}", order[evaluated.job])
        evaluations[key] = evaluated

    unassigned = []
    flexible = (job for job in jobs.values() if not job.fixed_crew)
    for job in sorted(flexible, key=lambda row: (row.priority, row.closes, row.id)):
        candidates = [key for key in routes if job.skills <= crews[key].skills]
        failures = set()
        best = None
        for key in candidates:
            route = routes[key]
            for position in range(len(route) + 1):
                proposed = route[:position] + [job] + route[position:]
                evaluated = simulate(crews[key], proposed, travel)
                if isinstance(evaluated, Failure):
                    failures.add(evaluated.kind)
                    continue
                rank = (evaluated["drive"] - evaluations[key]["drive"],
                        evaluated["visits"][position]["end"], key, position)
                if best is None or rank < best[0]:
                    best = rank, proposed, evaluated
        if best is None:
            reasons = [FAILURES[key] for key in FAILURES if key in failures]
            unassigned.append({"job": job.id, "point": job.point,
                               "reasons": reasons or ["У бригад нет всех требуемых навыков."]})
            continue
        _, proposed, evaluated = best
        key = evaluated["crew"]
        routes[key], evaluations[key] = proposed, evaluated
    return {"routes": list(evaluations.values()), "unassigned": unassigned, "total": len(jobs),
            "drive": sum(row["drive"] for row in evaluations.values())}


def visit_changes(previous, current):
    def schedule(plan):
        assigned = {
            visit["job"]: (route["crew"], visit["start"])
            for route in plan["routes"] for visit in route["visits"]
        }
        assigned.update({visit["job"]: ("", None) for visit in plan["unassigned"]})
        return assigned
    before, after = schedule(previous), schedule(current)
    return [{"job": key, "before": before.get(key), "after": after.get(key)}
            for key in sorted(set(before) | set(after)) if before.get(key) != after.get(key)]
